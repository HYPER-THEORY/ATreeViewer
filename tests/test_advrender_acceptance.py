"""ARP frame acceptance suite: what a bypass frame has to prove (owner dev2).

Runnable two ways, no pytest (contract 7)::

    py -3.11 -m unittest tests.test_advrender_acceptance
    ATREEVIEWER_FULL=1 py -3.11 -m unittest tests.test_advrender_acceptance

Two tiers, split the way ``tests/test_advrender_ao.py`` splits its own:

* ``TestArpParameterModel`` needs no device and always runs. It pins the switch
  shape, the value domains and the declared sample count that every frame case
  below reads its own limits from.
* ``TestArpFrame`` samples actual pictures. Every case is gated on
  ``ATREEVIEWER_FULL=1`` AND a live device, in ``setUp``, so a machine with no
  backend skips with a reason instead of failing, and so the default tier never
  pays for a converged frame chain that would blow the 50 s selftest budget.

No golden hash and no remembered level: every picture claim here is either exact
(two byte streams equal, one mask empty, one channel dominance flip, an empty texel of
an ARP frame equal to ``background.expected_bytes`` for the frame's own camera) or
ordered (a monotone chain of frame means, a centroid nearer one face than another, a
picture no dimmer than the same body drawn unlit), and each case states in its docstring
the mechanism that makes the relation hold rather than merely the numbers it saw. Where a
magnitude does appear it is a ratio between two quantities measured inside the same case,
or a border argument about one texel of sampling disagreement, never a constant copied out
of a run.

The two picture levels the branch ships with -- the light rig's intensities and the tone
white point -- are calibrated rather than neutral, and the calibration argument is written
into ``params.py`` above the table entries. The cases that mask on brightness or claim a
black window run on the ``background=False`` arm (see ``EMPTY_LUMA``), and the gradient the
tone pass now carries for the other arm is pinned by
``test_an_arp_frame_that_asked_for_a_background_draws_the_shipped_ramp``.

The driver shape is ``cache/arp_probe/arp_frame_trace.py``: ``make_renderer``,
then ``set_materials`` *before* ``set_items`` (``_rebuild_draws`` skips an item
whose material bind group is missing, so items first would hand back an empty
frame -- the same ordering ``Controller._frame`` states for the CLI), then
``set_camera``, then the ARP state, then the seam switch last, then
``render_to_array``, which pumps to ``convergence_frames_needed()`` == 0 before
it downloads. The fixtures are ``tests/test_render_channels.py``'s, not a second
copy of a cube.

Every frame case is green on this tree, including the shadow group's two,
``test_the_shadow_group_is_reported_live_and_darkens_the_frame`` and
``test_the_shadow_controls_are_ordered_by_the_filter_they_name``. Those cases were written
as the record of a stage that painted a map nothing read, and their docstrings still carry
the numbers of that run -- history, not a standing claim of expected failure. The suite
holds no ``expectedFailure`` and nothing in this file writes.
"""

from __future__ import annotations

import ast
import os
import re
import sys
import unittest

# Make the package importable when run as a script from the worktree root or
# from the tests directory, exactly as the other render suites do.
_HERE = os.path.dirname(os.path.abspath(__file__))
_ROOT = os.path.dirname(_HERE)
if _ROOT not in sys.path:
    sys.path.insert(0, _ROOT)

import numpy as np  # noqa: E402

from atreeviewer.render import offscreen  # noqa: E402
from atreeviewer.render import renderer as renderer_module  # noqa: E402
from atreeviewer.render.advrender import params as arp_params  # noqa: E402
from atreeviewer.render.advrender import pipeline as arp_pipeline  # noqa: E402

FULL = os.environ.get("ATREEVIEWER_FULL", "") == "1"

SHADERS_DIR = os.path.join(_ROOT, "atreeviewer", "render", "shaders")
ADVRENDER_DIR = os.path.join(_ROOT, "atreeviewer", "render", "advrender")

#: The frame size ``tests/test_render_channels.py`` frames its fixtures at, so
#: ``fit_view``'s aspect and the viewport agree and the cube is not sheared.
WIDTH, HEIGHT = 480, 300
OTHER_WIDTH, OTHER_HEIGHT = 432, 270

#: ``luma > EMPTY_LUMA`` is the ARP geometry mask. The tone map is a fullscreen
#: pass over a cleared window, and it answers a texel it hit with byte 0 in all
#: three channels only where the frame asked for no background: an empty texel of
#: a background-on frame carries the contract 4.3 gradient, which is a mid grey at
#: the horizon and nowhere near zero. So the mask is the ``background=False`` mask,
#: and every case that reads it (or reads "the frame is black where it is empty")
#: asks for that arm -- which is also the arm those cases measured before the
#: gradient arrived in the tone pass, so the numbers they quote still mean the same
#: thing. ``test_an_arp_frame_that_asked_for_a_background_draws_the_shipped_ramp``
#: is what pins the other arm, and it compares to ``background.expected_bytes``
#: rather than to a mask.
EMPTY_LUMA = 0.5


def _grown(mask, radius):
    """The boolean mask with a square of ``radius`` texels added on every side.

    ``np.roll`` wraps, which is harmless here: the border it invents is inside the region the
    callers already exclude, and a padded copy would need a second name.
    """
    out = mask.copy()
    for dy in range(-int(radius), int(radius) + 1):
        for dx in range(-int(radius), int(radius) + 1):
            out |= np.roll(np.roll(mask, dy, axis=0), dx, axis=1)
    return out


def _nothing(*_args):
    """A cleanup body whose only work is to keep its arguments referenced until it runs."""


class _SpelledAs(object):
    """An object whose whole claim to be a value is that printing it looks like one.

    ``params.coerce`` used to interrogate an unknown type with ``str()``, so anything here
    that spells a legal token was a legal value: an object printing ``"aces"`` selected a
    tone operator, one printing ``"8"`` was a sample count, and a dict with three numeric
    keys was a direction because ``list()`` of it has three items. Every refusal row that
    names this class is a case where the old gate accepted and the picture changed.
    """

    def __init__(self, text):
        self._text = text

    def __str__(self):
        return self._text

    def __repr__(self):
        return "<spelled %r>" % (self._text,)


def _channels():
    """The module that owns the offscreen fixtures, imported on first use.

    Imported lazily so the default tier never pays for the render stack's import
    chain a second time and, more importantly, so no wgpu device is created
    unless a frame case actually runs.
    """
    from tests import test_render_channels as trc

    return trc


class TestArpParameterModel(unittest.TestCase):
    """The table, the switch set and the declared sample count: no device, no frame."""

    def test_the_table_is_the_single_source_of_the_switch_shape(self):
        """SPEC 8's parameter table, and the accessors that must agree with it.

        The counts are the contract's, not a snapshot of a mood: ten groups, one
        entry per name, and every helper reading the same ``ARP_PARAMS`` tuple
        rather than a list somebody kept beside it. ``format_value``/``parse`` are
        the CLI's round trip (README's ``arp <key> <value>`` verb), so a default
        that does not survive text form would make ``arp reset`` answer a different
        number than the panel shows.
        """
        self.assertEqual(50, len(arp_params.ARP_PARAM_NAMES))
        self.assertEqual(50, len(arp_params.ARP_PARAMS))
        self.assertEqual(10, len(arp_params.ARP_GROUPS))
        self.assertEqual(len(arp_params.ARP_PARAM_NAMES),
                         len(set(arp_params.ARP_PARAM_NAMES)))
        partition = []
        for group in arp_params.ARP_GROUPS:
            partition.extend(arp_params.names_in_group(group))
        self.assertEqual(sorted(arp_params.ARP_PARAM_NAMES), sorted(partition),
                         "a table key is in no group or in two of them")
        defaults = arp_params.defaults()
        self.assertEqual(set(arp_params.ARP_PARAM_NAMES), set(defaults))
        for item in arp_params.ARP_PARAMS:
            self.assertIs(item, arp_params.spec(item.name))
            self.assertEqual(item.default, defaults[item.name], item.name)
            self.assertEqual(item.group, arp_params.group_of(item.name), item.name)
            self.assertIn(item.kind, arp_params.KINDS)
            if item.kind in ("float", "count"):
                self.assertLessEqual(item.minimum, item.maximum, item.name)
        self.assertEqual(defaults, arp_params.normalize(defaults))
        self.assertEqual((), arp_params.changed(defaults, defaults))
        for key in arp_params.ARP_PARAM_NAMES:
            text = arp_params.format_value(key, defaults[key])
            self.assertEqual(defaults[key], arp_params.parse(key, text),
                             "%s does not survive its own CLI text form" % key)

    def test_out_of_domain_values_are_refused_by_name(self):
        """A refused value never reaches the frame, and the sentence names the domain.

        ``params.coerce`` is the only gate between the panel, the ``arp`` verb and
        the packed ``ARPPARAMS`` block, so it has to reject a number outside its
        slider, a mode outside its choices, a count outside its ladder and a vector
        of the wrong arity -- each with the accepted set written into the message,
        because the refusal is what the status bar shows the user (contract 10.73:
        a rejected value must not move the table either).

        The second half of the table is the *type* hole, which is the same contract
        with a different failure mode: a value that is not text and not a number used
        to be interrogated with ``str()``, so it became whatever its ``__str__``
        spelled. ``None`` was the one that bit -- ``str(None)`` is the word ``none``,
        which ``tone.operator`` now ships as a real choice, so a half-filled state
        silently selected a mode instead of refusing. The rows below are every
        non-string input that spells a legal token after ``str()`` (``_SpelledAs``),
        every one that spells one after ``list()`` (a three-key dict for a vector),
        and the two text grammars Python accepts that neither the panel nor the CLI
        nor a session file can produce: a Unicode digit (``float("\\uff11")`` is 1.0)
        and an underscore separator (``float("0.000_1")`` is in range). Those two are
        refusals because the rest of the project's grammar is ASCII digits, and a
        value that only ``float()`` understands is a value no ``format_value`` can
        print back. A key is held to the same rule: an object that prints a declared
        key used to address that row, so the key rows below are the same hole on the
        other argument.
        """
        cases = (
            ("ground.offset", 0.5, "0..0.05"),
            ("tone.exposure", -1.0, "0..8"),
            ("tone.operator", "agx", "aces, filmic, none, reinhard"),
            ("shadow.mode", "cascade", "pcf, pcss, vsm"),
            ("dfao.steps", 3, "2, 4, 6, 8, 12, 16"),
            ("gtao.samples", 7, "4, 8, 16, 32"),
            ("light.dir", (1.0, 2.0), "three numbers"),
            ("ground.color", "red", "three numbers"),
            # The widened rows refuse one past their new edge, not their old one.  Each
            # of these was the value the visual audit typed and got a refusal for; the
            # band now covers it, so the refusal has to move out with the ceiling.
            ("dfao.range", 4.5, "0..4"),
            ("shadow.radius", 8.5, "0..8"),
            ("shadow.vsm_blur", 32.5, "0..32"),
            ("shadow.samples", 1024, "4, 8, 16, 32"),
            ("ground.size", 0.5, "1..128"),
            ("light.ambient_intensity", 16.5, "0..16"),
            ("tone.white", 0.04, "0.05..8"),
            # A mode is text or nothing. The three rows are the incident, the same trap one
            # token away (``False`` against a hypothetical choice named ``false``) and the
            # general form: an object that only prints a choice.
            ("tone.operator", None, "aces, filmic, none, reinhard"),
            ("tone.operator", False, "aces, filmic, none, reinhard"),
            ("tone.operator", _SpelledAs("aces"), "aces, filmic, none, reinhard"),
            ("shadow.mode", _SpelledAs("vsm"), "pcf, pcss, vsm"),
            ("tone.operator", "", "one of"),
            # A bool is an ``int`` in Python, so a switch has to be a bool and a number has to
            # not be a bool; both directions are the same one-line rule stated twice.
            ("enable", 1, "true or false"),
            ("enable", _SpelledAs("true"), "true or false"),
            ("enable", "perhaps", "true or false"),
            # A count is the ladder, in any spelling ``float`` reads, and the ladder member is
            # stored as an ``int`` -- see the identity asserts below the loop.
            ("gtao.samples", None, "4, 8, 16, 32"),
            ("gtao.samples", _SpelledAs("8"), "4, 8, 16, 32"),
            ("gtao.samples", True, "4, 8, 16, 32"),
            ("gtao.samples", "\uff18", "4, 8, 16, 32"),
            ("gtao.samples", "1_6", "4, 8, 16, 32"),
            ("gtao.samples", "inf", "4, 8, 16, 32"),
            ("gtao.samples", float("inf"), "4, 8, 16, 32"),
            ("dfao.steps", 4.5, "2, 4, 6, 8, 12, 16"),
            # A float keeps its range sentence for a number and swaps it for the finite one for
            # the three values ``float()`` reads that no slider can hold.
            ("tone.exposure", None, "0..8"),
            ("tone.exposure", _SpelledAs("2.0"), "0..8"),
            ("tone.exposure", [1.0], "0..8"),
            ("tone.exposure", "", "0..8"),
            ("tone.exposure", "   ", "0..8"),
            ("tone.exposure", "\uff11", "0..8"),
            ("tone.exposure", "0.000_1", "0..8"),
            ("tone.exposure", "nan", "finite"),
            ("tone.exposure", float("nan"), "finite"),
            ("tone.exposure", float("inf"), "finite"),
            ("tone.exposure", 10 ** 400, "0..8"),
            # A vector is three numbers in text or in a sequence, and nothing else. The dict is
            # the row ``list(raw)`` used to accept: three numeric keys are three pieces.
            ("light.dir", None, "three numbers"),
            ("light.dir", {"1": 0.0, "2": 0.0, "3": 0.0}, "three numbers"),
            ("light.dir", _SpelledAs("1, 2, 3"), "three numbers"),
            ("light.dir", (1, 2, 3, 4), "three numbers"),
            ("light.dir", (1.0, 2.0, None), "three numbers"),
            ("light.dir", (1.0, float("nan"), 0.0), "three finite numbers"),
            ("ground.color", " , , ", "three numbers"),
            ("ground.color", "1,,2", "three numbers"),
            ("ground.color", "1, 2, red", "three numbers"),
            ("ground.color", ("1", "2", "x"), "three numbers"),
        )
        for name, value, wanted in cases:
            with self.assertRaises(ValueError) as caught:
                arp_params.coerce(name, value)
            message = str(caught.exception)
            self.assertIn("arp " + name, message, message)
            self.assertIn(wanted, message, message)
            self.assertNotIn("\n", message, message)
        # An unknown key refuses with its *type*, never with its text, so a caller cannot use
        # ``__str__`` to name a key it was not holding.
        for key in (None, 1, True, _SpelledAs("tone.operator"), ["tone.operator"]):
            with self.assertRaises(ValueError) as caught:
                arp_params.coerce(key, "aces")
            self.assertIn("unknown arp parameter", str(caught.exception))
            self.assertNotIn("tone.operator", str(caught.exception),
                             "a key reached the table through its text form")
            self.assertIs(False, arp_params.is_known(key))
        with self.assertRaises(ValueError) as caught:
            arp_params.normalize({_SpelledAs("tone.white"): 3.0})
        self.assertIn("keys must be text", str(caught.exception))
        self.assertFalse(arp_params.is_known("ground.aos"))
        with self.assertRaises(ValueError):
            arp_params.coerce("ground.aos", True)
        # Identity, the other half of the type rule: what a kind *stores* is what its packer
        # reads. A count is an ``int`` even when the caller hands over ``8.0``, and a float is a
        # ``float`` even when the caller hands over ``1``, because a lane of the ``ARPPARAMS``
        # block is typed and ``changed()`` compares the table to itself.
        self.assertEqual(8, arp_params.coerce("gtao.samples", 8.0))
        self.assertIs(int, type(arp_params.coerce("gtao.samples", 8.0)))
        self.assertEqual(8, arp_params.coerce("gtao.samples", "8.0"))
        self.assertIs(float, type(arp_params.coerce("tone.exposure", 2)))
        self.assertIs(True, arp_params.coerce("enable", True))
        state = arp_params.defaults()
        with self.assertRaises(ValueError):
            broken = dict(state)
            broken["tone.white"] = 0.0
            arp_params.normalize(broken)
        self.assertEqual(state, arp_params.normalize(state))
        # A legal text value still round trips through the refusal gate: the rows above refuse
        # spellings, not domains, and ``none`` has to stay typeable as a mode.
        self.assertEqual("none", arp_params.coerce("tone.operator", "NONE"))
        self.assertEqual(0.0, arp_params.coerce("tone.exposure", "0"))

    def test_the_mode_code_maps_cover_every_mode_choice(self):
        """The ABI spells the two enumerated keys as integers; the table owns the names.

        ``TONE_OPERATOR_CODE`` and ``SHADOW_MODE_CODE`` are the packer's side of
        ``tone.operator`` and ``shadow.mode``. A choice the map did not know would
        pack as 0, which is a legal code for a different entry, so the two tables
        have to agree exactly and the default has to be a name the shader decodes.
        """
        self.assertEqual(("aces", "filmic", "none", "reinhard"),
                         tuple(arp_params.spec("tone.operator").choices))
        self.assertEqual(set(arp_params.spec("tone.operator").choices),
                         set(arp_params.TONE_OPERATOR_CODE))
        self.assertEqual(set(arp_params.spec("shadow.mode").choices),
                         set(arp_params.SHADOW_MODE_CODE))
        self.assertEqual(1, arp_params.TONE_OPERATOR_CODE["aces"],
                         "the table's default tone operator is not the code 1 the shader decodes")
        self.assertEqual("aces", arp_params.defaults()["tone.operator"])
        self.assertEqual(arp_params.GROUND_PLANE_ID, 4294967295)
        self.assertEqual("arp_enable", arp_params.WGSL_FIELD_OVERRIDES["enable"])

    def test_arp_targets_are_declared_single_sample_without_a_second_probe(self):
        """SPEC 5.2 from the declaration side; the device side is in the frame tier.

        ``ARP_TARGET_SAMPLES`` is a module constant and not something derived from
        state, which is why none of the table's sample-ish keys (``gtao.samples``,
        ``shadow.samples``, ``contact.steps`` -- all march and PCF counts) can lift
        an ARP attachment above one sample. The live-set half of the same rule is
        ``TestArpFrame.test_a_live_arp_frame_allocates_only_single_sample_targets``.

        The other half is that "how many samples does this device give the shipped
        chain" is asked once. ``device.msaa_sample_count`` is that single probe --
        README says the shipped 4x is decided by it and nothing else -- so no module
        under ``advrender`` may read it in code: a second call is a second answer, which
        is how a rule like this acquires a drift path. The scan is over the syntax tree
        rather than the text because ``advrender/__init__.py`` documents the rule in its
        own module docstring, and a test that failed on prose would only teach the next
        reader to delete the sentence.
        """
        self.assertEqual(1, renderer_module.ARP_TARGET_SAMPLES)
        self.assertEqual(32, renderer_module.ARP_CONVERGENCE_FRAMES)
        for key in ("gtao.samples", "shadow.samples", "dfao.steps", "contact.steps"):
            self.assertEqual("count", arp_params.spec(key).kind, key)
        for name in sorted(os.listdir(ADVRENDER_DIR)):
            if not name.endswith(".py"):
                continue
            path = os.path.join(ADVRENDER_DIR, name)
            with open(path, encoding="ascii") as handle:
                tree = ast.parse(handle.read(), path)
            for node in ast.walk(tree):
                self.assertNotEqual("msaa_sample_count", getattr(node, "attr", None),
                                    "advrender/%s asks the MSAA probe a second time" % name)

    def test_the_shadow_stage_mirrors_of_the_table_agree_with_the_table(self):
        """The two hand-kept copies of a table domain, pinned to the table.

        ``advrender/shadow.py`` keeps its own spellings of the two enumerated shadow domains --
        ``SHADOW_MODES``/``SHADOW_MODE_CODE``/``ARP_SHADOW_*`` for the filter mode, and
        ``SHADOW_TAP_CHOICES`` for ``shadow.samples`` -- because the stage packs a block of its
        own and cannot take the table's ``str`` keys into a ``uint`` lane. That is a duplicated
        constant in the sense the lane rule cares about: a value the table can hold that the
        stage would refuse, or the reverse, is a key that passes the gate and then mis-packs.
        ``params.py`` documents the same relation in a comment and nothing checked it, so the
        drift path was open.

        The read is over the syntax tree and the names are required to exist: a renamed constant
        has to fail here rather than turn the case into a pass over an empty set. The other two
        mirrors of this table are pinned elsewhere and not repeated here -- ``cli/protocol.py``'s
        ``ARP_KEYS`` and README's ARP table are both held by ``tests/test_static_rules.py``
        against ``ARP_PARAMS``' declaration order.
        """
        wanted = ("SHADOW_MODES", "SHADOW_MODE_CODE", "SHADOW_TAP_CHOICES",
                  "ARP_SHADOW_PCF", "ARP_SHADOW_PCSS", "ARP_SHADOW_VSM")
        path = os.path.join(ADVRENDER_DIR, "shadow.py")
        with open(path, encoding="ascii") as handle:
            tree = ast.parse(handle.read(), path)
        found = {}
        for node in tree.body:
            if not isinstance(node, ast.Assign):
                continue
            for target in node.targets:
                if isinstance(target, ast.Name) and target.id in wanted:
                    found[target.id] = ast.literal_eval(node.value)
        self.assertEqual(set(wanted), set(found),
                         "advrender/shadow.py no longer declares one of the mirrored names")
        mode = arp_params.spec("shadow.mode")
        taps = arp_params.spec("shadow.samples")
        self.assertEqual(tuple(mode.choices), found["SHADOW_MODES"],
                         "the stage's mode list is not the table's")
        self.assertEqual(dict(arp_params.SHADOW_MODE_CODE), found["SHADOW_MODE_CODE"],
                         "the stage codes a mode differently than the table does")
        for label, const in (("pcf", "ARP_SHADOW_PCF"), ("pcss", "ARP_SHADOW_PCSS"),
                             ("vsm", "ARP_SHADOW_VSM")):
            self.assertEqual(arp_params.SHADOW_MODE_CODE[label], found[const],
                             "%s is not the code the table gives %s" % (const, label))
        self.assertEqual(tuple(taps.choices), tuple(found["SHADOW_TAP_CHOICES"]),
                         "the stage's tap ladder is not the table's shadow.samples ladder")
        self.assertIn(taps.default, found["SHADOW_TAP_CHOICES"])
        self.assertIn(mode.default, found["SHADOW_MODES"])

    def test_the_history_clear_keys_are_keys_a_frame_can_move(self):
        """Two tables decide what drops an accumulation, and they must not disagree.

        ``pipeline._state_key`` is the pipeline's answer: only switch-shaped keys are
        part of it, so a continuous knob cannot cost a reconvergence by itself -- its
        docstring's reason for leaving a radius out is that restarting for one "would throw
        away a converged image for a change the accumulation is designed to average".
        ``renderer.ARP_HISTORY_KEYS`` is the seam's answer: the keys ``set_arp_params``
        clears the history for without waiting for the next frame's comparison. Three
        relations follow and all are pinned here. Every name the seam lists has to be a key
        the table knows *and* a key a caller can actually move off its default, or the entry
        is dead text that can never appear in ``params.changed`` and so never fires. Every
        gate in ``_SWITCHES`` -- the map that decides which pass runs -- has to be inside the
        state key, or a switch can change the route while the accumulation goes on averaging
        frames of the old one; and toggling one has to change the key. Nothing the state key
        reads may be a name the table does not have.

        The two lists are deliberately not equal, and one difference in each direction is
        worth recording rather than asserting. The seam also clears on ``enable``, which is
        not in the state key because the master switch does not need a comparison to be
        noticed: ``set_arp_enabled`` runs its own teardown. And the seam also clears on
        ``shadow.extent``, which the pipeline's key omits on purpose -- an extent is a radius
        inside a pass, not a change of which texel a pass reads, so the accumulation is
        supposed to average it. That entry therefore throws away a converged picture for a
        change the other table says is free to accept; it is unobservable today because no
        shadow pass is registered at all, so it is recorded here and in the run report
        instead of asserted as a law the frame tier could check.
        """
        self.assertEqual(("shadow", "visibility", "hiz", "shading", "dfao", "gtao",
                          "contact", "composite", "taa", "smaa", "tonemap"),
                         tuple(arp_pipeline.PASS_SLOTS))
        self.assertEqual(tuple(arp_pipeline.PASS_SLOTS), tuple(arp_pipeline.stage_names()))
        for name in arp_pipeline.CORE_SLOTS:
            self.assertIn(name, arp_pipeline.PASS_SLOTS)
        self.assertEqual(32, arp_pipeline.ARP_CONVERGENCE_FRAMES)
        for name in renderer_module.ARP_HISTORY_KEYS:
            self.assertIn(name, arp_params.ARP_PARAM_NAMES,
                          "the seam clears history for a key the table does not have")
        state = arp_params.defaults()
        key = arp_pipeline._state_key(state)
        switch_keys = {name for name, _value in key}
        for name, value in (("tone.exposure", 4.0), ("gtao.power", 4.0),
                            ("light.dir", (0.0, 1.0, 0.0)),
                            ("ground.color", (1.0, 0.0, 0.0)), ("contact.length", 0.9),
                            ("taa.jitter", 0.0), ("dfao.range", 1.0)):
            moved = dict(state)
            moved[name] = value
            self.assertEqual(key, arp_pipeline._state_key(moved),
                             "%s only changes a value inside one pass and must not move the "
                             "switch key" % name)
        for name in switch_keys:
            self.assertIn(name, arp_params.ARP_PARAM_NAMES,
                          "the pipeline gates the accumulation on a key it invented: %s" % name)
        for name, gate in arp_pipeline._SWITCHES.items():
            if not gate:
                continue
            self.assertIn(gate, switch_keys,
                          "%s is gated by %s, a key the accumulation would not notice"
                          % (name, gate))
            self.assertIn(gate, arp_params.ARP_PARAM_NAMES,
                          "%s is gated by a key the table does not have" % name)
            flipped = dict(state)
            flipped[gate] = not state[gate]
            self.assertNotEqual(key, arp_pipeline._state_key(flipped),
                                "toggling %s leaves the switch key alone" % gate)
        for name in renderer_module.ARP_HISTORY_KEYS:
            item = arp_params.spec(name)
            if item.kind == "bool":
                value = not state[name]
            elif item.choices:
                value = next(v for v in item.choices if v != state[name])
            else:
                value = item.maximum
            moved = dict(state)
            moved[name] = value
            self.assertNotEqual(state[name], value,
                                "%s has no second value in its own domain" % name)
            self.assertIn(name, arp_params.changed(state, arp_params.normalize(moved)),
                          "the seam lists %s as a history key, but no value of it can ever "
                          "register as a change" % name)

    def test_every_table_key_reaches_the_frame(self):
        """A key in the table is a promise that something on the way to a frame reads it.

        The law: each of the 50 names has at least one consumer outside the table
        itself -- a WGSL field the packed ``ARPPARAMS`` block exposes, spelled by
        ``params.wgsl_field`` (which is why ``enable`` arrives as ``arp_enable``), or the
        key named as a string in a module that builds the frame, ``renderer.py`` included
        because the seam packs part of the shadow block itself. ``params.py`` is excluded
        deliberately: its lane table mentions all 50 keys, so counting it would make the
        check vacuous. A key with no consumer is not a switch waiting for a stage to
        notice it, it is a dead row the panel can move while the picture never answers,
        and no sentence in ``fidelity_notes()["arp"]`` can ever say so because no code is
        on a path where learning it was skipped would mean anything.

        FINDING, once red and now a live invariant rather than a promise. Two keys
        reached nothing when the group landed. ``ground.ao`` ("Ground Receives AO", flag
        lane 3 of ``arp_abi.wgsl:ArpParams``) was packed and never sampled:
        ``arp_shade.wgsl`` branched on ``arp_params.ground_shadow`` for the shadow term
        alone and the composite in ``arp_post.wgsl`` multiplied
        ``min(gtao, dfao) * contact`` with no test for what the texel is, so the plane was
        darkened by a term the table offered the user a switch for. It is read now by
        ``arp_ao.wgsl:arp_ao_ground_exempt``, which every AO kernel tests before it stores,
        which is what makes the flag mean something in either direction. ``shadow.vsm_blur``
        was lane 46 written and never sampled, because ``arp_lib_shadow.wgsl`` takes its
        smoothing width from a uniform field while ``shadow.py`` had kept a constant of its
        own; the stage now reads the key into the radius it uploads, so the lane is asked
        about rather than inherited.

        The check is textual, and it is weak in a stated direction: a module may name a key
        in a dict it never consults, and a WGSL field may be declared in ``ArpParams`` and
        only ever stored to. The frame cases are what turns "someone wrote the word" into
        "moving it moves texels", and they say so per group --
        ``test_the_gtao_group_darkens_the_picture`` and its neighbours.
        """
        shaders = {}
        for name in sorted(os.listdir(SHADERS_DIR)):
            if name.endswith(".wgsl") and name != "arp_abi.wgsl":
                with open(os.path.join(SHADERS_DIR, name), encoding="ascii") as handle:
                    shaders[name] = handle.read()
        modules = {}
        for name in sorted(os.listdir(ADVRENDER_DIR)):
            if name.endswith(".py") and name != "params.py":
                with open(os.path.join(ADVRENDER_DIR, name), encoding="ascii") as handle:
                    modules[name] = handle.read()
        with open(os.path.join(_ROOT, "atreeviewer", "render", "renderer.py"),
                  encoding="ascii") as handle:
            modules["renderer.py"] = handle.read()
        dead = []
        for key in arp_params.ARP_PARAM_NAMES:
            field = arp_params.wgsl_field(key)
            pattern = re.compile(r"\b" + re.escape(field) + r"\b")
            readers = [name for name, source in shaders.items() if pattern.search(source)]
            readers += [name for name, source in modules.items()
                        if '"' + key + '"' in source or "'" + key + "'" in source]
            if not readers:
                dead.append("%s (block field %s)" % (key, field))
        self.assertEqual([], dead,
                         "arp table keys nothing reads, so the panel can move them and "
                         "no frame changes: %s" % ", ".join(dead))


class TestArpFrame(unittest.TestCase):
    """Frame cases: skipped whole when the FULL tier or a live device is absent.

    The gate lives in ``setUp`` (calling ``skipTest`` there) because unittest runs
    ``setUp`` before the test body, so a body-level skip would still pay for the
    device probe -- the same reason ``tests/test_advrender_ao.py`` gives for
    ``TestAoGpu``. Every arm is built through ``new_renderer``, which registers the
    disposal, so a case that fails halfway leaves no renderer behind.
    """

    def setUp(self):
        if not FULL:
            self.skipTest("ARP frame case: ATREEVIEWER_FULL=1 required")
        trc = _channels()
        if trc._STATE.get("device") is None and trc._STATE.get("skip") is None:
            trc.setUpModule()
        self.device = trc._STATE.get("device")
        if self.device is None:
            self.skipTest("no wgpu device for the ARP frame cases: %s"
                          % (trc._STATE.get("skip") or "the probe returned none"))
        self.trc = trc

    # -- drivers ----------------------------------------------------------

    def new_renderer(self, width=None, height=None):
        """A renderer holding the shared cube fixture.

        Materials before items, for the reason ``Controller._frame`` gives:
        ``_rebuild_draws`` skips an item whose material bind group is missing, so a
        row that has not been uploaded yet draws as nothing.
        """
        renderer = offscreen.make_renderer(width or WIDTH, height or HEIGHT,
                                           device=self.device)
        self.addCleanup(renderer.dispose)
        renderer.set_materials(self.trc._STATE["default_materials"])
        renderer.set_items([self.trc._STATE["cube_item"]])
        renderer.set_camera(*self.trc._STATE["cube_camera"])
        return renderer

    def arp_frame(self, background=True, **over):
        """One converged ARP frame, plus the renderer that made it.

        Both switches move together because the controller says they must:
        ``Controller.ARP_SWITCH_KEY`` is ``enable``, and writing that key arms the
        branch in the same step, so "table enable true, seam off" is not a state the
        application can reach -- and the table's ``enable`` is what
        ``arp_ground.wgsl`` tests before it draws the plane.

        ``background`` is the shipped ``set_background_enabled`` switch, and on an ARP
        frame it now selects a pipeline as well as a clear value: an opaque clear gets
        the ``tone_bg`` variant, which lays the contract 4.3 ramp under the texels the
        depth buffer reports as empty, and a transparent one gets plain ``tone``, whose
        empty texels leave at byte 0. The cases that mask on brightness or claim a
        black window pass ``background=False``; the ramp itself is what
        ``test_an_arp_frame_that_asked_for_a_background_draws_the_shipped_ramp``
        measures.

        A fresh renderer per arm is not tidiness, it is the law: a table the kept renderer has
        never been handed moves the scene revision and the ARP parameter key, and ``_sync_state``
        treats either as a reason to drop the accumulation, so arms driven from one
        kept renderer would measure a partially refilled history. Replaying a table it
        already holds is deliberately free of that -- ``set_arp_params`` returns on an equal
        state -- which is what lets a still viewport converge at all.
        ``test_the_same_state_requested_twice_returns_the_same_bytes`` is what makes
        the fresh-session form meaningful.
        """
        state = arp_params.defaults()
        state["enable"] = True
        state.update(over)
        renderer = self.new_renderer()
        if not background:
            renderer.set_background_enabled(False)
        renderer.set_arp_params(state)
        renderer.set_arp_enabled(True)
        return renderer, offscreen.render_to_array(renderer)

    def shipped_frame(self, background=True):
        renderer = self.new_renderer()
        if not background:
            renderer.set_background_enabled(False)
        return renderer, offscreen.render_to_array(renderer)

    @staticmethod
    def _replay_frame_push(renderer):
        """The state ``Controller._push_to_renderer`` hands over on every frame, unchanged.

        Read back off the renderer itself rather than hardcoded, so this is the replay a
        running session performs and not a copy of the menu defaults. Every one of these
        setters routes through ``_write_frame``, which is where the scene revision used to
        move once per call.
        """
        camera = renderer._camera
        renderer.set_camera(camera["view"], camera["proj"], camera["eye"])
        renderer.set_channel(renderer.channel)
        renderer.set_vertex_color_mode(renderer.vertex_color_mode())
        renderer.set_selection_highlight(renderer.selection_highlight_enabled())
        renderer.set_mip(renderer._mip)
        renderer.set_alpha_clip(renderer._alpha_clip)

    def multi_range_renderer(self):
        """A renderer holding a body that carries more than one material range.

        The cube fixture cannot exercise a per-range read: it is one range, so row 0 of
        every merged stream is the only row anyone asks for. ``brick_voxel_geometry`` is
        two separated boxes over two ranges, which is what makes it worth a fixture of its
        own rather than another camera on the cube.
        """
        from atreeviewer.render import _fake, camera_util
        from atreeviewer.render.geometry import RenderItem

        voxels = _fake.brick_voxel_geometry(representation_index=2, lod_error=0.12)
        # ``GpuGeometry.owner`` is a weakref back to the decoded source, and the cpu
        # re-pack that feeds the merged streams refuses a geometry whose source has been
        # collected -- it is the only merge path left when the uploaded buffers carry no
        # COPY_SRC. A live scene owns its model, so the fixture has to own its source for
        # as long as the case runs, which is what the cleanup registration is for.
        self.addCleanup(_nothing, voxels)
        identity = np.diag([1.0, 1.0, 1.0, 1.0]).astype(np.float32)
        renderer = offscreen.make_renderer(WIDTH, HEIGHT, device=self.device)
        self.addCleanup(renderer.dispose)
        renderer.set_materials(self.trc._STATE["default_materials"])
        geometry = renderer.geometry_cache.upload(voxels, identity)
        renderer.set_items([RenderItem(
            geo=geometry, node=2, representation_index=2)])
        renderer.set_camera(*camera_util.fit_view(
            voxels.bounds, float(WIDTH) / float(HEIGHT))[:3])
        renderer.set_background_enabled(False)
        return renderer

    def multi_range_arp_frame(self, **over):
        """The same body through the bypass chain, on its own renderer."""
        renderer = self.multi_range_renderer()
        state = arp_params.defaults()
        state["enable"] = True
        state.update({"ground.enable": False, "shadow.enable": False,
                      "gtao.enable": False, "contact.enable": False,
                      "dfao.enable": False, "taa.enable": False,
                      "light.ambient_intensity": 1.0})
        state.update(over)
        renderer.set_arp_params(state)
        renderer.set_arp_enabled(True)
        return renderer, offscreen.render_to_array(renderer)

    def two_body_renderer(self):
        """A renderer holding two separate bodies, so one has something to occlude.

        ``brick_voxel_geometry`` beside the cube: two nodes means two draw records means
        two world boxes in the DFAO table, which is the smallest scene where a bounding
        volume of one body stands between another body's surface and the sky. One body
        cannot: its own box is the container of every one of its surfaces, and SPEC 5.4's
        distance field is built from boxes, not from solids.
        """
        renderer = offscreen.make_renderer(WIDTH, HEIGHT, device=self.device)
        self.addCleanup(renderer.dispose)
        renderer.set_materials(self.trc._STATE["default_materials"])
        renderer.set_items([self.trc._STATE["cube_item"], self.trc._STATE["voxel_item"]])
        renderer.set_camera(*self.trc._STATE["scene_camera"])
        renderer.set_background_enabled(False)
        return renderer

    def two_body_arp_frame(self, **over):
        """The two body scene through the bypass chain."""
        renderer = self.two_body_renderer()
        state = arp_params.defaults()
        state["enable"] = True
        state.update({"ground.enable": False, "shadow.enable": False,
                      "gtao.enable": False, "contact.enable": False,
                      "dfao.enable": False, "taa.enable": False,
                      "light.ambient_intensity": 1.0})
        state.update(over)
        renderer.set_arp_params(state)
        renderer.set_arp_enabled(True)
        return renderer, offscreen.render_to_array(renderer)

    def visibility_draws(self, renderer):
        """How many table rows the visibility raster was handed for this frame."""
        members = dict(renderer._arp.stage("visibility").members)
        return int(members["arp-visibility"].stats().get("draws", 0))

    # -- readouts ---------------------------------------------------------

    @staticmethod
    def luma(pixels):
        return pixels[:, :, :3].astype(np.float64).mean(axis=2)

    def painted(self, pixels):
        """Coverage from brightness -- valid only on a ``background=False`` arm.

        See ``EMPTY_LUMA``: an ARP frame that was handed an opaque clear paints its
        empty texels with the shipped gradient, so on that arm this mask is the whole
        window and every assertion built on it goes vacuous.
        """
        return self.luma(pixels) > EMPTY_LUMA

    def changed_texels(self, left, right):
        return int((np.abs(left.astype(np.int32) - right.astype(np.int32))
                    .max(axis=2) > 0).sum())

    def passes(self, renderer):
        return renderer.stats()["arp"]["pipeline"]["passes"]

    def pass_line(self, renderer, name):
        report = self.passes(renderer)[name]
        return ("%s registered=%s in_route=%s encoded=%s encodes=%d skips=%d failures=%d "
                "reason=%s" % (name, report["registered"], report["in_route"],
                               report["encoded"], report["encodes"], report["skips"],
                               report["failures"], report["last_reason"] or "none"))

    # -- the shipped path is not rewritten ---------------------------------

    def test_turning_arp_back_off_restores_the_shipped_readback_byte_for_byte(self):
        """SPEC 7.1's first promise: the bypass is a side path, not a rewrite.

        Three readbacks of one scene have to be one byte stream: a renderer never
        told about ARP, one handed the table's defaults with the seam still off, and
        one that ran a full converged ARP frame and was then switched off again. The
        third is the load-bearing case -- an ARP session must not leave so much as a
        cleared target or a stale uniform behind -- and it is why the seam is one
        ``if`` deep in ``_render``: everything below the ``_arp_enabled`` branch
        (pass A, the resolve, pass B) runs exactly as it would have.

        The colours of the two paths are not comparable and this case does not
        compare them: the shipped arm draws the fake cube with the unlit
        ``vertex_normal`` material the stock table gives it, so the agreement asserted
        is only ever between two shipped-path frames. ``_arp_note_lane`` is asserted
        with it: ``None`` before a first frame, ``[]`` once the branch is let go.
        """
        _untouched, untouched = self.shipped_frame()
        armed = self.new_renderer()
        armed.set_arp_params(arp_params.defaults())
        defaults_off = offscreen.render_to_array(armed)
        self.assertEqual(0, self.changed_texels(untouched, defaults_off),
                         "handing a renderer the ARP table changed its shipped frame in "
                         "%d texels" % self.changed_texels(untouched, defaults_off))
        self.assertIsNone(armed._arp,
                          "_ensure_arp built a pipeline for a session that never asked")
        self.assertIsNone(armed.fidelity_notes()["arp"],
                          "the arp note lane is populated for a session that never ran")
        used, _arp_frame = self.arp_frame()
        self.assertTrue(used.stats()["arp"]["active"], used.stats()["arp"]["reason"])
        used.set_arp_enabled(False)
        restored = offscreen.render_to_array(used)
        self.assertEqual(0, self.changed_texels(untouched, restored),
                         "an ARP session left the shipped readback different in %d texels"
                         % self.changed_texels(untouched, restored))
        section = used.stats()["arp"]
        for key in ("enabled", "asked", "active"):
            self.assertIs(False, section[key], key)
        self.assertEqual(renderer_module.ARP_TARGET_SAMPLES, section["samples"])
        self.assertEqual([], used.fidelity_notes()["arp"],
                         "the note lane still carries sentences after the branch was let go")
        self.assertEqual(0, used.convergence_frames_needed(),
                         "an off session still asks the viewport for convergence frames")
        self.assertGreaterEqual(section["frames"], arp_pipeline.ARP_CONVERGENCE_FRAMES,
                                "the session claims it went active after only %d frames"
                                % section["frames"])
        self.assertEqual(0, self.changed_texels(restored, offscreen.render_to_array(used)),
                         "the shipped path behind a finished ARP session is not stable")

    def test_the_same_state_requested_twice_returns_the_same_bytes(self):
        """Determinism, because every other claim in this file is a byte comparison.

        Two renderers, same fixture, same table, each pumped to convergence by the
        same call, agree texel for texel. The TAA history and the jitter sequence are
        the two ways to break that, and both are keyed to the frame index rather than
        to wall time or a process-wide counter, so a converged frame is a function of
        the state alone. Without this case the byte-equality claims below would be
        indistinguishable from luck.
        """
        over = {"ground.enable": True, "light.dir": (1.0, 1.0, 0.0)}
        _first, left = self.arp_frame(**over)
        _second, right = self.arp_frame(**over)
        self.assertEqual(0, self.changed_texels(left, right),
                         "the same ARP state answered %d different texels"
                         % self.changed_texels(left, right))
        _third, flipped = self.arp_frame(**dict(over, **{"tone.operator": "filmic"}))
        self.assertNotEqual(0, self.changed_texels(left, flipped),
                            "a table change answered the identical frame")

    # -- what the frame is made of ----------------------------------------

    def test_the_ground_plane_is_an_arp_only_object_that_follows_its_knobs(self):
        """SPEC 5's synthetic ground: a plane the shipped path has never heard of.

        ``sources.py`` contributes one extra draw whose node id is
        ``GROUND_PLANE_ID`` and whose extent comes from ``ground.size``/
        ``ground.offset``, and ``arp_ground.wgsl`` skips it unless both the master
        ``arp_enable`` flag and ``ground_enable`` are set. Four consequences, all
        asserted:

        * the plane exists only inside ARP -- the same table on a renderer whose seam
          is off is byte identical to the plain shipped frame;
        * adding it is additive: no texel the object-only frame painted goes missing,
          the new region reaches the left, right and bottom borders (what a plane of
          ``ground.size`` 6 under a fitted camera must do), its rows are contiguous
          from the horizon down, and the horizon lands inside the object's own
          vertical span rather than above it, because the plane runs through the
          scene centre at a camera pitched down from there;
        * ``ground.color`` is the plane's albedo: every plane texel changes, and no
          texel that both arms leave unpainted changes, which is exact rather than a
          threshold because the arms run with ``background=False``, where a texel ARP
          never hit is a hard zero in all four bytes. The change is not perfectly
          confined -- some texels inside the object's silhouette move a level, because
          the TAA accept box of a texel that borders the plane reads the plane into it
          -- so what is asserted is the ratio: the plane's own mean change dominates
          its bleed;
        * ``ground.offset`` sinks the plane, so the region it adds can only grow and
          its horizon can only rise, and ``ground.size`` orders the regions by
          inclusion, with the smallest slider value adding nothing at all.

        Every ARP arm here is a ``background=False`` arm on purpose. The plane's own
        borders are read from ``painted``, and on a frame that was handed an opaque
        clear the empty texels carry the gradient instead of zero, so the mask would be
        the whole window and the region this case measures would be the sky.
        """
        plain, untouched = self.shipped_frame()
        idle = self.new_renderer()
        state = arp_params.defaults()
        state["ground.enable"] = True
        idle.set_arp_params(state)
        idle_frame = offscreen.render_to_array(idle)
        self.assertEqual(0, self.changed_texels(untouched, idle_frame),
                         "the ARP ground plane leaked into a frame whose seam is off")

        _off, cube_only = self.arp_frame(background=False, **{"ground.enable": False})
        _on, with_ground = self.arp_frame(background=False, **{"ground.enable": True})
        cube_mask = self.painted(cube_only)
        added = self.painted(with_ground) & ~cube_mask
        self.assertEqual(0, int((cube_mask & ~self.painted(with_ground)).sum()),
                         "adding the ground lost %d texels the object had painted"
                         % int((cube_mask & ~self.painted(with_ground)).sum()))
        rows, cols = np.where(added)
        self.assertGreater(rows.size, 1000, "the ground plane covered %d texels" % rows.size)
        self.assertEqual(0, cols.min(), "the ground does not reach the left border")
        self.assertEqual(WIDTH - 1, cols.max(), "the ground does not reach the right border")
        self.assertEqual(HEIGHT - 1, rows.max(), "the ground does not reach the bottom border")
        cube_rows = np.where(cube_mask.any(axis=1))[0]
        self.assertLess(cube_rows.min(), rows.min(),
                        "the plane's horizon (%d) starts above the object's top row (%d)"
                        % (rows.min(), cube_rows.min()))
        self.assertLess(rows.min(), cube_rows.max(),
                        "the plane's horizon (%d) is below the object's bottom row (%d)"
                        % (rows.min(), cube_rows.max()))
        self.assertEqual(list(range(rows.min(), HEIGHT)),
                         sorted(set(rows.tolist())),
                         "the ground region has holes in its row coverage")

        _r, red = self.arp_frame(background=False, **{"ground.enable": True,
                                       "ground.color": (1.0, 0.04, 0.04)})
        _b, blue = self.arp_frame(background=False, **{"ground.enable": True,
                                        "ground.color": (0.04, 0.04, 1.0)})
        delta = np.abs(red.astype(np.int32) - blue.astype(np.int32)).max(axis=2)
        unpainted = ~self.painted(red) & ~self.painted(blue)
        self.assertFalse(bool((delta[unpainted] > 0).any()),
                         "the ground colour reached %d texels neither arm hits"
                         % int((delta[unpainted] > 0).sum()))
        self.assertEqual(0, int((delta[added] == 0).sum()),
                         "the ground colour left %d plane texels untouched"
                         % int((delta[added] == 0).sum()))
        self.assertLess(float(delta[~added].mean()), float(delta[added].mean()) / 100.0,
                        "the ground colour's bleed over the rest of the frame (%.4f) is not "
                        "subordinate to its own effect on the plane (%.2f)"
                        % (delta[~added].mean(), delta[added].mean()))
        red_band = red[added][:, :3].mean(axis=0)
        blue_band = blue[added][:, :3].mean(axis=0)
        self.assertGreater(red_band[0], red_band[2], "the red arm is not red on the plane")
        self.assertGreater(blue_band[2], blue_band[0], "the blue arm is not blue on the plane")

        sweep = []
        for offset in (0.0, 0.02, 0.05):
            _o, px = self.arp_frame(background=False, **{"ground.enable": True,
                                                      "ground.offset": offset})
            region = self.painted(px) & ~cube_mask
            sweep.append((int(region.sum()), int(np.where(region.any(axis=1))[0].min())))
        self.assertTrue(all(later[0] >= earlier[0]
                            for earlier, later in zip(sweep, sweep[1:])),
                        "a deeper ground.offset shrank the plane it reveals: %s" % sweep)
        self.assertTrue(all(later[1] <= earlier[1]
                            for earlier, later in zip(sweep, sweep[1:])),
                        "a deeper ground.offset moved the horizon down: %s" % sweep)
        sizes = []
        for size in (1.0, 6.0, 40.0):
            _s, px = self.arp_frame(background=False, **{"ground.enable": True,
                                                      "ground.size": size})
            sizes.append(self.painted(px) & ~cube_mask)
        self.assertEqual(0, int(sizes[0].sum()),
                         "a ground.size 1 plane still covered %d texels" % int(sizes[0].sum()))
        self.assertEqual(0, int((sizes[1] & ~sizes[2]).sum()),
                         "the larger plane is not a superset of the smaller one")

    def test_light_direction_selects_the_lit_face(self):
        """``arp_shade.wgsl`` shades ``ndl = max(dot(n, light_dir), 0.0)``.

        A box has six axis-aligned faces, so with the ambient term at zero and every
        AO group off, the lit set for a direction has to be the camera-visible faces
        whose normal has a positive dot with it -- and empty when none does. The
        fixture's camera comes from ``camera_util.fit_view``, whose default direction
        ``(0.65, 0.45, 0.62)`` puts the eye in the all-positive octant, so exactly the
        three faces on the eye's side of each axis are visible and the opposite
        directions must leave the frame black to the byte. Both arms run with
        ``background=False``, which is what makes "black" mean "lit by nothing": on the
        other arm the empty texels carry the gradient, and a frame the light missed
        would still read as a lit sky to both the byte-maximum test and the centroid.

        The centroid half is the analytic part, and it is what makes this a law about
        direction rather than about brightness: projecting each visible face's centre
        through the very ``view`` and ``proj`` the fixture was framed with says where
        that face lands on screen, and the lit texels of a direction have to gather
        around the face that direction selects. Which face is which is solved from
        the camera here, not remembered from a run.
        """
        view, proj, eye = (np.asarray(m, np.float64)
                           for m in self.trc._STATE["cube_camera"][:3])
        bounds = np.asarray(self.trc._STATE["cube_item"].geo.bounds, np.float64)
        center = 0.5 * (bounds.min(axis=0) + bounds.max(axis=0))
        half = 0.5 * (bounds.max(axis=0) - bounds.min(axis=0))
        screen = []
        for axis in range(3):
            toward = 1.0 if eye[axis] > center[axis] else -1.0
            point = center.copy()
            point[axis] += toward * half[axis]
            clip = proj @ view @ np.array([point[0], point[1], point[2], 1.0])
            ndc = clip[:2] / clip[3]
            screen.append(((0.5 - ndc[1] * 0.5) * HEIGHT, (ndc[0] * 0.5 + 0.5) * WIDTH))
        base = {"ground.enable": False, "gtao.enable": False, "dfao.enable": False,
                "contact.enable": False, "light.ambient_intensity": 0.0}
        for axis in range(3):
            toward = 1.0 if eye[axis] > center[axis] else -1.0
            away = [0.0, 0.0, 0.0]
            away[axis] = -toward
            _a, dark = self.arp_frame(background=False,
                                    **dict(base, **{"light.dir": tuple(away)}))
            self.assertEqual(0, int(dark[:, :, :3].max()),
                             "a light pointing away from every visible face lit %d texels "
                             "up to level %d" % (int((self.luma(dark) > 0.0).sum()),
                                                 int(dark[:, :, :3].max())))
            aimed = [0.0, 0.0, 0.0]
            aimed[axis] = toward
            _b, lit = self.arp_frame(background=False,
                                   **dict(base, **{"light.dir": tuple(aimed)}))
            mask = self.luma(lit) > 1.0
            count = int(mask.sum())
            self.assertGreater(count, 500,
                               "the visible face of axis %d lit %d texels" % (axis, count))
            rows = float((np.arange(HEIGHT) * mask.sum(axis=1)).sum()) / count
            cols = float((np.arange(WIDTH) * mask.sum(axis=0)).sum()) / count
            distances = [float(np.hypot(rows - p[0], cols - p[1])) for p in screen]
            order = sorted(range(3), key=lambda i: distances[i])
            self.assertEqual(axis, order[0],
                             "light along axis %d put its centroid (%.1f, %.1f) nearest face "
                             "%d, distances %s" % (axis, rows, cols, order[0],
                                                   ", ".join("face %d: %.1f" % (i, d)
                                                             for i, d in enumerate(distances))))
            self.assertLess(distances[order[0]] * 3.0, distances[order[1]],
                            "the face assignment is not decisive: %s"
                            % ", ".join("face %d: %.1f" % (i, d)
                                        for i, d in enumerate(distances)))

    def test_the_arp_frame_paints_the_same_object_the_shipped_frame_paints(self):
        """The two paths are not colour comparable, so the comparison is geometry.

        The shipped offscreen chain draws the fake cube with the unlit
        ``vertex_normal`` material, which is why its centre texel is a flat
        ``(255, 127, 127)``; ARP shades the same mesh, so the byte streams disagree
        everywhere and a colour comparison would measure two materials rather than two
        pipelines. What has to agree is where the object is: same ``view``, same
        ``proj``, same draw list, same silhouette.

        Both masks are built the same way -- a texel counts as object if the frame is
        not the empty region there -- and both arms are taken with
        ``set_background_enabled(False)`` so the gradient cannot be mistaken for
        coverage: an ARP frame that was handed an opaque clear paints its empty texels
        with that same ramp, which would make this case measure 100 percent agreement
        between two different silhouettes. The bound is a border argument, not a remembered number: ARP
        rasterises single sample and the shipped chain at the device's sample count, so
        the two disagree along the silhouette by about one texel, the cube here is
        about 210 texels across, and one texel of border on a shape that size is a few
        percent of the intersection. Off by more than a texel of camera, or a draw list
        that lost a face, cannot clear 0.90.
        """
        _s, shipped = self.shipped_frame(background=False)
        _a, arp = self.arp_frame(background=False, **{"ground.enable": False})
        ship_mask = shipped[:, :, 3] > 0
        arp_mask = self.painted(arp)
        self.assertFalse(bool((shipped[~ship_mask][:, :3] != 0).any()),
                         "the shipped frame with its background off is not transparent black")
        self.assertFalse(bool((arp[~arp_mask][:, :3] != 0).any()),
                         "ARP left colour where it hit nothing")
        intersection = int((arp_mask & ship_mask).sum())
        union = int((arp_mask | ship_mask).sum())
        self.assertGreater(intersection / float(max(union, 1)), 0.90,
                           "the two paths disagree about the silhouette: %d texels shared of "
                           "%d (arp %d, shipped %d)"
                           % (intersection, union, int(arp_mask.sum()), int(ship_mask.sum())))
        arp_rows = np.where(arp_mask.any(axis=1))[0]
        ship_rows = np.where(ship_mask.any(axis=1))[0]
        arp_cols = np.where(arp_mask.any(axis=0))[0]
        ship_cols = np.where(ship_mask.any(axis=0))[0]
        self.assertLessEqual(abs(int(arp_rows.min()) - int(ship_rows.min())), 3,
                             "the silhouettes start %d rows apart"
                             % abs(int(arp_rows.min()) - int(ship_rows.min())))
        self.assertLessEqual(abs(int(arp_rows.max()) - int(ship_rows.max())), 3,
                             "the silhouettes end %d rows apart"
                             % abs(int(arp_rows.max()) - int(ship_rows.max())))
        self.assertLessEqual(abs(int(arp_cols.min()) - int(ship_cols.min())), 3,
                             "the silhouettes start %d columns apart"
                             % abs(int(arp_cols.min()) - int(ship_cols.min())))
        self.assertLessEqual(abs(int(arp_cols.max()) - int(ship_cols.max())), 3,
                             "the silhouettes end %d columns apart"
                             % abs(int(arp_cols.max()) - int(ship_cols.max())))

    def test_an_arp_frame_that_asked_for_a_background_draws_the_shipped_ramp(self):
        """Contract 4.3's gradient reaches an ARP frame, at the shipped byte values.

        ``background.py`` is the CPU twin of ``background.wgsl``, and the shipped frame is
        its proof. An ARP frame runs no gradient pass of its own: the post chain's tone map
        is the only writer of the colour target and it covers every texel of the window, so
        the bypass either carries the ramp itself or ``set_background_enabled(True)`` asks
        for a picture it never gets. What carries it is ``arp_post.wgsl``:``fs_tone_bg``,
        which sends the texels the depth attachment reports as empty through
        ``arp_post_background`` -- the elevation of the pixel's own view ray, the same
        ``SKY_TOP`` and ``GROUND_BOTTOM``, the same interleaved gradient noise -- instead of
        tone mapping them. The numbers are restated in WGSL because SPEC section 14's include
        chain hands an ARP pass only ``arp_abi.wgsl`` and ``common.wgsl``; this case is what
        makes that copy pinned rather than trusted, so a coefficient edited in one file and
        not the other fails here.

        The sky region is read from the arm that has no ramp: with the background off an
        empty texel answers the clear, alpha byte included, so ``alpha == 0`` is the depth
        test's own verdict rather than a brightness proxy. Six claims about those texels.
        They are not black -- the first is the one the defect was, and it is stated about the
        whole region, because a frame whose sky is uniform zero has no background whatever
        its alpha says. They are the twin to within one byte, the border being the f32
        ``fract`` of the noise term against the twin's f64 one plus the rounding the 8 bit
        store does, which together cannot move a texel more than a step -- and the shipped
        frame of the same camera is held to that same border over the same texels, because a
        tolerance nobody else needs is a constant chosen to fit. What separates a copy of the
        same map from a gradient that merely happens to be nearby is the mean: the two frames
        land within two hundredths of a byte of each other's disagreement from the twin, and
        neither figure is a level remembered from a run. The ramp runs darker as
        the ray drops, which an even fill of the right average colour cannot pass, and its
        texels are opaque, which is the half a widget-behind-the-canvas caller reads. And the
        ramp does not eat the scene: the texels the frame's own alpha byte calls opaque stay
        within one byte of what the same state paints with the background off. The case used
        to state that identity over ``alpha != 0`` and it was correct then: the tone pass copied
        its input alpha straight to the display, so a non-zero byte meant a hit and the two
        entry points differed nowhere else. The alpha lane is an accumulated coverage now, so
        ``alpha != 0`` is a range and not a verdict, and the mask has to be its opaque end --
        and under the dev7e F1 ruling the range itself has changed shape at a converged
        frame: a fringe texel the depth word calls sky at a freeze frame is handed on with
        ``a = 0``, so the partly covered band the temporal arm used to accumulate (1112
        texels on this fixture, spread across the range) retires to a 71-texel sliver whose
        coverage never falls below 254, and the sky side of the fringe answers alpha byte 0
        at the ramp. The claims that ran through the coverage lane's middle therefore run
        through the retirement now, and they are stronger for it: the leaf edge does not
        blend the sky in partially, it hands the texel to the ramp outright.

        Four regions, each masked and each named: the sky texels the depth buffer reports as
        empty, which carry the ramp; the body the frame covers completely, which must not
        change beyond what its own alpha cannot resolve; the fringe the retirement committed
        -- alpha byte 0 inside the grown ring -- which must be the ramp and must move with
        the switch; and the
        analytic ground plane, drawn by a second pair of arms with ``ground.enable`` true,
        which is a hit like any other geometry and has to keep its own colour against a ramp
        that would otherwise be free to repaint the lower half of the window.
        """
        from atreeviewer.render import background as bg

        over = {"ground.enable": False}
        _on, arp = self.arp_frame(**over)
        off_renderer, black = self.arp_frame(background=False, **over)
        _s, shipped = self.shipped_frame()
        twin = np.rint(bg.expected_bytes(HEIGHT, WIDTH, off_renderer._camera["view"],
                                        off_renderer._camera["proj"])).astype(np.int16)
        sky = black[:, :, 3] == 0
        self.assertGreater(int(sky.sum()), 1000,
                           "the fixture left no texel the depth buffer calls empty, so there "
                           "is nothing to ask a background about")
        self.assertFalse(bool((arp[sky][:, :3] == 0).all()),
                         "an ARP frame asked for a background painted every one of its %d "
                         "empty texels byte zero in all three channels: the gradient the "
                         "shipped chain draws has no counterpart in the post chain"
                         % int(sky.sum()))
        # Both frames are compared over the same texels: the ARP arm's own coverage, grown by
        # three. One path resolves the cube at the device's sample count and the other
        # rasterises single sample, so the two disagree about the last ring of edge texels,
        # and the shipped gradient pass writes an opaque alpha everywhere -- its alpha is not
        # a coverage mask, which is why the ring comes from the ARP arm that has none.
        ring = self.painted(black)
        empty = ~_grown(ring, 3)
        self.assertGreater(int(empty.sum()), 1000, "no interior sky survived the ring")
        dev = np.abs(arp[:, :, :3].astype(np.int16) - twin).max(axis=2)
        ship_dev = np.abs(shipped[:, :, :3].astype(np.int16) - twin).max(axis=2)
        worst = int(np.argmax(np.where(empty, dev, 0)))
        self.assertEqual(0, int((dev[empty] > 1).sum()),
                         "%d empty texels of an ARP frame are more than one byte from "
                         "background.expected_bytes for this camera, worst at row %d column %d"
                         % (int((dev[empty] > 1).sum()), worst // WIDTH, worst % WIDTH))
        self.assertLess(float(dev[empty].mean()), 0.2,
                        "the ARP frame's empty texels average %.4f bytes from the twin, which "
                        "is not that gradient with a different noise phase"
                        % float(dev[empty].mean()))
        self.assertEqual(0, int((ship_dev[empty] > 1).sum()),
                         "the shipped frame is now more than one byte from its own twin in %d "
                         "sky texels, so the border this case holds ARP to is no longer the "
                         "border the twin paints" % int((ship_dev[empty] > 1).sum()))
        self.assertLess(abs(float(dev[empty].mean()) - float(ship_dev[empty].mean())), 0.02,
                        "the shipped ramp averages %.4f bytes from the twin and the ARP ramp "
                        "%.4f, so the two are not one map however well each fits a byte"
                        % (float(ship_dev[empty].mean()), float(dev[empty].mean())))
        columns = [c for c in range(WIDTH) if not self.painted(black)[:, c].any()]
        self.assertGreaterEqual(len(columns), 8,
                                "the fixture leaves no clear column to read the ramp down")
        strip = arp[:, columns, :3].astype(np.float64).mean(axis=2)
        self.assertGreater(float(strip[0].mean()), float(strip[HEIGHT // 2].mean()),
                           "the ARP background does not get darker toward the horizon: top "
                           "row %.1f against the middle %.1f"
                           % (float(strip[0].mean()), float(strip[HEIGHT // 2].mean())))
        self.assertGreater(float(strip[HEIGHT // 2].mean()), float(strip[HEIGHT - 1].mean()),
                           "the ARP background stops falling above the bottom of the frame: "
                           "middle %.1f against last row %.1f"
                           % (float(strip[HEIGHT // 2].mean()),
                              float(strip[HEIGHT - 1].mean())))
        self.assertEqual(255, int(arp[sky, 3].min()),
                         "the ramp reaches the colour bytes and not the alpha byte, so a "
                         "canvas composited over a widget still sees a hole where its sky is")
        opaque = black[:, :, 3] == 255
        edge = (black[:, :, 3] > 0) & (black[:, :, 3] < 255)
        # The dev7e F1 ruling retires the sky side of the temporal arm's antialiasing
        # band: at a freeze frame whose depth word calls the window sky, ``cs_taa``
        # hands the history on with ``a = 0``, so a fringe texel the jitter walk puts
        # over open sky commits to the ramp at its first frozen sky phase and its
        # alpha byte leaves the partly covered range. This fixture's partly covered
        # population measured 1112 on the build the 100 calibration was written on
        # and 71 with the ruling in; the edge the compositing claims below run on
        # still exists, and the retirement is one change per texel per hold.
        self.assertGreater(int(edge.sum()), 50,
                           "the arm with no background reported %d partly covered texels, so "
                           "the coverage lane has no edge to composite against and the region "
                           "this case is about does not exist in the fixture" % int(edge.sum()))
        shift = np.abs(arp[:, :, :3].astype(np.int32) - black[:, :, :3].astype(np.int32))
        moved = shift.max(axis=2)
        self.assertEqual(0, int((moved[opaque] > 1).sum()),
                         "%d texels the frame called opaque moved more than one byte when the "
                         "background switch moved, so the gradient reaches the shaded body and "
                         "not only the gaps in it" % int((moved[opaque] > 1).sum()))
        # The dev7e F1 ruling re-shapes the band the old composite claim ran on. At a
        # freeze frame whose depth word calls the window sky, ``cs_taa`` hands the
        # history on with ``a = 0``, so a fringe texel the jitter walk puts over open
        # sky commits to the ramp at its first frozen sky phase: the partly covered
        # band the pre-fix build accumulated here (1112 texels, coverage spread across
        # the range, more than half of them moving with the switch) is retired to a
        # 71-texel sliver whose coverage never falls below 254 and whose ramp reach is
        # under a byte. What the claim watched for -- the sky showing through the leaf
        # edge, at the ramp's byte values -- now lives on the texels the retirement
        # created: alpha byte 0 inside the grown ring, the depth word's own verdict,
        # sitting at the shipped ramp byte for byte on the background arm and moving
        # with the switch, every texel of it (measured: 3762 texels, dev max 1,
        # 3762 of 3762 moved past a byte).
        retired = _grown(self.painted(black), 3) & (black[:, :, 3] == 0)
        self.assertGreater(int(retired.sum()), 1000,
                           "the retirement left %d committed fringe texels, so there is no "
                           "retired band to ask the ramp of" % int(retired.sum()))
        self.assertEqual(0, int((dev[retired] > 1).sum()),
                         "%d retired fringe texels are more than one byte from "
                         "background.expected_bytes, so the sky side of the fringe is not "
                         "the ramp the depth word calls for" % int((dev[retired] > 1).sum()))
        self.assertGreater(int((moved[retired] > 1).sum()), int(retired.sum()) // 2,
                           "of %d retired fringe texels only %d changed by more than a byte "
                           "when the background switch moved, so the retirement is not "
                           "reaching the composite"
                           % (int(retired.sum()), int((moved[retired] > 1).sum())))
        self.assertGreaterEqual(int(black[:, :, 3][edge].min()), 250,
                                "the surviving partly covered band holds alpha %d at its "
                                "floor: the temporal arm is re-accumulating a graded fringe "
                                "the retirement retired"
                                % int(black[:, :, 3][edge].min()))
        # A partly covered texel gets mix(ramp, colour, cover), so it can only travel from the
        # colour toward the ramp and never past it. Measured as an elementwise gap against
        # |twin - colour| plus one byte of store rounding, this is both the direction claim and
        # the magnitude claim: a texel that moved away from its ramp, or further than the ramp
        # is from it, overshoots the bound even when the plain mix would not.
        gap = np.abs(twin.astype(np.int32) - black[:, :, :3].astype(np.int32)) + 1
        self.assertEqual(0, int(((shift > gap)[edge]).sum()),
                         "%d partly covered texels moved further from their background-off value "
                         "than the shipped ramp is from that value, so the blend is not the "
                         "coverage compositing the alpha byte describes"
                         % int(((shift > gap)[edge]).sum()))
        body = self.luma(arp)[self.painted(black)]
        ceiling = float(arp[empty][:, :3].astype(np.float64).mean(axis=1).max())
        self.assertGreater(float(np.percentile(body, 10)), ceiling,
                           "the brightest luma the background reaches is %.1f and the tenth "
                           "percentile of the shaded body is %.1f, so a tenth of the scene "
                           "sinks into its own sky" % (ceiling, float(np.percentile(body, 10))))

        # The third region: the analytic ground plane, which is where "confined to the empty
        # texels" stops being a claim about the sky. The plane is drawn by the visibility pass
        # and writes its own depth, so every texel it covers is a hit for ``arp_post_is_sky``;
        # a plane row whose interpolated depth ran out to the far value would be read as empty
        # and repaint the lower half of the frame with the gradient, and the ramp would then
        # still be byte-exact -- over the wrong texels. Measured on this fixture the plane is
        # 64 359 texels spanning row 101 to the bottom edge and the full width. Pre-fix 63 976
        # of them sat at alpha byte 255 and 383 graded the horizon band rows 101-135 where the
        # plane meets the tree; under the dev7e F1 ruling the horizon's graded band is
        # committed to the ramp at its first frozen sky phase -- 467 texels now answer alpha
        # byte 0 there and not one is partly covered -- and of the opaque ones, none is byte
        # zero, none moved between the two arms, and none comes within four bytes of the twin
        # -- a solid fill the way a plane should be read. The retired band is the exception
        # the body region already established, and it is claimed as one: every one of the 467
        # takes the ramp byte for byte and moves with the switch.
        _g1, ground_on = self.arp_frame(**{"ground.enable": True})
        _g2, ground_off = self.arp_frame(background=False, **{"ground.enable": True})
        plane = self.painted(ground_off) & ~self.painted(black)
        prows, _pcols = np.where(plane)
        self.assertGreater(prows.size, 1000,
                           "the ground switch added %d texels beyond the object, so there is no "
                           "plane region to ask the ramp to stay off" % prows.size)
        self.assertEqual(HEIGHT - 1, int(prows.max()),
                         "the plane region stops at row %d of %d, so it never reaches the bottom "
                         "of the frame where its depth is farthest from the eye"
                         % (int(prows.max()), HEIGHT - 1))
        solid = plane & (ground_off[:, :, 3] == 255)
        # The dev7e F1 ruling retires the plane's own horizon the same way it retires
        # the object fringe: the partly covered band the pre-fix build held here (383
        # texels in rows 101-135, 359 of them taking the ramp through the coverage
        # lane) is committed to the ramp at its first frozen sky phase, and the
        # horizon now answers alpha byte 0 where it used to grade -- measured 467
        # texels, none partly covered. The claims the band carried move to them: the
        # shipped ramp byte for byte, and moving with the switch, every texel.
        retired_plane = plane & (ground_off[:, :, 3] == 0)
        self.assertGreater(int(retired_plane.sum()), 100,
                           "the plane region has %d texels the retirement committed to "
                           "alpha byte 0, so the horizon this block is about is neither "
                           "graded nor retired" % int(retired_plane.sum()))
        fringe = plane & (ground_off[:, :, 3] > 0) & (ground_off[:, :, 3] < 255)
        self.assertEqual(0, int(fringe.sum()),
                         "the plane region holds %d partly covered texels: a graded horizon "
                         "band has come back under the retirement" % int(fringe.sum()))
        self.assertEqual(0, int((ground_on[plane][:, :3] == 0).all(axis=1).sum()),
                         "the ground plane left %d of its own texels at byte zero in all three "
                         "channels on a frame that was handed an opaque clear"
                         % int((ground_on[plane][:, :3] == 0).all(axis=1).sum()))
        pdev = np.abs(ground_on[:, :, :3].astype(np.int32)
                      - ground_off[:, :, :3].astype(np.int32)).max(axis=2)
        self.assertEqual(0, int((pdev > 0)[solid].sum()),
                         "the background switch moved %d texels the ground plane covers completely, "
                         "so the ramp is not confined to the texels the frame does not fill"
                         % int((pdev > 0)[solid].sum()))
        self.assertGreater(int((pdev > 1)[retired_plane].sum()), int(retired_plane.sum()) // 2,
                           "of %d retired horizon texels only %d changed by more than a byte "
                           "when the background switch moved, so the retirement is not "
                           "reaching the composite"
                           % (int(retired_plane.sum()), int((pdev > 1)[retired_plane].sum())))
        ptwin = np.abs(ground_on[:, :, :3].astype(np.int16) - twin).max(axis=2)
        self.assertEqual(0, int((ptwin[retired_plane] > 1).sum()),
                         "%d retired horizon texels are more than one byte from "
                         "background.expected_bytes for their own row, so the sky the "
                         "retirement hands the horizon is not the shipped ramp"
                         % int((ptwin[retired_plane] > 1).sum()))
        self.assertEqual(0, int((ptwin[solid] <= 4).sum()),
                         "%d opaque plane texels sit within four bytes of background.expected_bytes "
                         "for their own row, so the plane cannot be told apart from a repainted "
                         "gradient" % int((ptwin[solid] <= 4).sum()))
        gempty = ~_grown(self.painted(ground_off), 3)
        self.assertGreater(int(gempty.sum()), 1000, "no interior sky survived the plane's horizon")
        self.assertEqual(0, int((ptwin[gempty] > 1).sum()),
                         "%d sky texels above the plane's horizon are more than one byte from the "
                         "twin once the plane is drawn, so the ramp and the plane disagree about "
                         "which texels are empty" % int((ptwin[gempty] > 1).sum()))

    def test_the_default_rig_pictures_the_body_no_darker_than_the_same_body_unlit(self):
        """The shipped defaults have to light what they draw, against a reference in frame.

        The bypass shades from the material table, and shading is a subtraction: a Lambert
        term no greater than one times a base colour, through a curve that maps
        ``tone.white`` to the top of the range. A frame can therefore be legal to the byte
        and unreadable to the eye, which is what the trio this case names shipped as -- a sun
        at its stored colour's own 0.64 linear, an ambient at a tenth of that, and a white
        point three times above anything the two could reach together. Their product put the
        whole picture in the toe of the curve. The levels and the argument for moving them are
        in ``params.py`` above ``light.intensity``, ``light.ambient_intensity`` and
        ``tone.white``; a case that demanded "brighter than some byte" would be a remembered
        constant, and the cases already in this file passed the old values, because they check
        that a frame is not black and the old frame was not black, it was dim.

        So the bound is the shipped arm of the same fixture, measured here.
        ``tests/test_render_channels.py`` draws its cube with the unlit ``vertex_normal``
        material: no light term touches it, so its picture is the base colour presented flat,
        which is the brightest honest rendering of that body a pipeline can produce. A lit
        pass is entitled to fall below it -- the faces turned away from the sun are supposed to
        be dark -- by a facet of a cube, where the lit set is a whole face and the percentile
        that reads it is stable rather than a single specular texel. The two claims are that
        the brightest one percent of an ARP frame of the default table reaches where the unlit
        body sits, and that its median does not fall more than a tenth below, which is what
        the ambient default exists to hold up. Both are ratios of quantities measured in this
        case, both arms share one coverage mask so the comparison cannot be of two pictures,
        and both run on the ``background=False`` arm for the reason ``EMPTY_LUMA`` gives. The
        case then asserts the dim trio the calibration replaced sits clearly below the shipped
        table at the top percentile and below the reference at the median: the gate has to be
        about the rig rather than about the fixture, and an ARP change that dimmed the picture
        again is exactly what this is here to catch.
        """
        over = {"ground.enable": False}
        _r, lit = self.arp_frame(background=False, **over)
        _r, dim = self.arp_frame(background=False, **{"light.intensity": 1.0,
                                                    "light.ambient_intensity": 1.0,
                                                    "tone.white": 2.2})
        _s, shipped = self.shipped_frame(background=False)
        ship_mask = shipped[:, :, 3] > 0
        self.assertGreater(int(ship_mask.sum()), 1000,
                           "the shipped fixture painted nothing, so there is no reference")
        self.assertEqual(0, int((self.painted(lit) ^ self.painted(dim)).sum()),
                         "the two default sets disagree about which texels the body covers, "
                         "in %d of them, so their levels would compare two pictures"
                         % int((self.painted(lit) ^ self.painted(dim)).sum()))
        reference = self.luma(shipped)[ship_mask]
        ref_p99 = float(np.percentile(reference, 99))
        ref_p50 = float(np.percentile(reference, 50))

        def levels(pixels):
            values = self.luma(pixels)[self.painted(pixels)]
            self.assertGreater(int(values.size), 1000, "the body covered almost nothing")
            return float(np.percentile(values, 99)), float(np.percentile(values, 50))

        lit_p99, lit_p50 = levels(lit)
        self.assertGreaterEqual(lit_p99, ref_p99,
                                "the default table put the brightest one percent of the body "
                                "at luma %.1f against the same body drawn unlit at %.1f, so "
                                "the rig cannot reach the top of the range"
                                % (lit_p99, ref_p99))
        self.assertGreaterEqual(lit_p50, 0.9 * ref_p50,
                                "the default table put the median texel of the body at luma "
                                "%.1f, below nine tenths of the unlit reference at %.1f, so "
                                "the shading is crushed rather than modelled"
                                % (lit_p50, ref_p50))
        dim_p99, dim_p50 = levels(dim)
        # The dim control used to be read as a crossing: ``dim_p99 < ref_p99``, the trio
        # failing to reach the unlit body's flat 169.7. That bound was about the curve as much
        # as about the rig, and this branch's ACES normalisation moved the curve: dividing the
        # fit by its own value at x = 1 lifts every aces frame by 1/0.8038 in linear, which is
        # 145 to 177 at this arm's top percentile while the reference held. Reading the control
        # between the two ARP arms instead keeps the gate -- the dim table has to sit clearly
        # below the shipped one -- and takes the display encode out of it. The median bound
        # against the reference below is the arm that still says "crushed", and it holds with
        # the reference unmoved: 147.3 against nine tenths of 169.7.
        self.assertLess(dim_p99, 0.8 * lit_p99,
                        "the trio the calibration replaced reaches %.1f at the top of the "
                        "body against the shipped table's %.1f, so this case is no longer "
                        "measuring what it was written to measure" % (dim_p99, lit_p99))
        self.assertLess(dim_p50, 0.9 * ref_p50,
                        "the trio the calibration replaced sits at %.1f against the unlit "
                        "median %.1f, so a passing comparison above says nothing about a dim "
                        "frame" % (dim_p50, ref_p50))
        self.assertGreater(lit_p50, dim_p50,
                           "the default table is no brighter than the rig it replaced: %.1f "
                           "against %.1f at the median of the body" % (lit_p50, dim_p50))

    # -- the groups that are supposed to darken ----------------------------

    def test_every_material_range_of_a_body_reaches_the_picture(self):
        """A two range body is missing a range in ARP that the shipped path still draws.

        The visibility raster walks the merged table one row per range and reads that
        row's ``params_row`` out of the merged DrawParams stream, so a stride taken from
        the record's *lane* count instead of its *byte* count puts every row after the
        first past the end of the buffer. Zeros there mean an all-zero object -> world
        matrix: the range collapses onto the origin, has no area, and rasterises nothing
        -- with no validation error and no note, because a draw that covers no texel is
        legal. The counter still says both draws were issued, which is why this case reads
        the picture rather than the report. ``tests/test_advrender_visibility.py``'s
        ``test_stream_strides_are_words_not_lanes`` pins the same relation without a
        device; this one is the pixel proof that the pin is the right number.

        The two paths are not colour comparable, so the comparison is geometry, exactly as
        ``test_the_arp_frame_paints_the_same_object_the_shipped_frame_paints`` argues for
        the cube: the shipped chain draws this body with both ranges whatever its shading
        model, and a lost range leaves one of its two boxes out of the silhouette. The threshold is the
        cube case's border argument reused -- single sample against the device's sample
        count on a body a few hundred texels across -- so it tolerates one texel of border and
        not a missing box.
        """
        shipped = self.multi_range_renderer()
        ship = offscreen.render_to_array(shipped)
        renderer, arp = self.multi_range_arp_frame()
        issued = self.visibility_draws(renderer)
        self.assertGreaterEqual(issued, 2,
                                "the brick fixture handed the visibility raster %d draws, "
                                "so there is no second range to look for" % issued)
        ship_mask = ship[:, :, 3] > 0
        arp_mask = self.painted(arp)
        self.assertGreater(int(ship_mask.sum()), 0, "the shipped frame lost the body too")
        intersection = int((arp_mask & ship_mask).sum())
        union = int((arp_mask | ship_mask).sum())
        self.assertGreater(intersection / float(max(union, 1)), 0.90,
                           "the two paths disagree about a %d-draw body: %d texels shared of "
                           "%d (arp %d over columns %d..%d, shipped %d over columns %d..%d)"
                           % (issued, intersection, union, int(arp_mask.sum()),
                              int(np.where(arp_mask.any(axis=0))[0].min()),
                              int(np.where(arp_mask.any(axis=0))[0].max()),
                              int(ship_mask.sum()),
                              int(np.where(ship_mask.any(axis=0))[0].min()),
                              int(np.where(ship_mask.any(axis=0))[0].max())))

    def test_the_dfao_group_darkens_the_picture_monotonically(self):
        """SPEC 5.4's composite is ``min(gtao, dfao) * contact``: a live term, and a law.

        The law first, because it is what the box source forces. ``cs_dfao_build`` is fed
        per-draw axis-aligned bounding boxes, and a box says where a draw's geometry lives,
        not that the space inside it is solid. So the march skips the box the receiver's own
        draw contributed, by the draw id the visibility buffer carries and not by any test of
        where the point sits: a neighbour's box that happens to contain the receiver stays an
        occluder, and the receiver's own never is. A lone body is therefore the exact test of
        that: one box, every surface inside it or outside it by a lift, and no second
        container anywhere. On the cube fixture with the ground off, turning DFAO on has to
        change *no texel at all* -- measured 0 of 144000, against 33093 while the exemption
        was a geometric margin around a shrunken copy of the box, which let a face lying on
        its own shell read as occluded. A lone body proves that and no more, and on the
        foliage asset both visible symptoms outlived it: the canopy stayed near black, and a
        branch box went on printing its footprint over 31280 floor texels of a 700 by 700
        frame, 14.4% of the visible ground. Both went only when a tight box stopped reading
        as a solid -- measured for mesh and voxel rows alike, the hull fill law in
        ``test_advrender_ao``, not this.

        The same chains ran on the single cube before the two-body scene existed and fell 31.0434
        to 23.4318 with a reversal past range 0.5. Those numbers were the self-occlusion: a march
        that stops on its own container resolves every knob against the surface it started in, so
        it never empties out and its step aliasing showed as a non-monotone tail. With the
        container rule the cube arm is the no-op above, and the fixed-step sampling caveat the
        reversal used to carry has no measured instance in the two-body scene, so it is stated
        where it belongs -- in the sampler's comment in ``arp_ao.wgsl`` -- rather than asserted
        from a picture.

        The darkening claims then need a scene with two containers, which is what
        ``two_body_arp_frame`` is: the cube and the brick body on a fitted scene camera, two
        nodes, two world boxes, so one body's bounds stand between the other's surfaces and
        the sky. There the group is live and ordered. ``dfao.range`` 0 samples nothing and the
        composite treats an absent term as one, so it is byte identical to the group being
        off -- the exact form of SPEC 5.4's rule that ``tests/test_advrender_ao.py`` pins at
        the composite's arithmetic. The range domain (0.0, 0.12, 0.25, 0.5, 1.0) is then held
        to three things it is actually measured to do: no texel of the frame is even one byte
        brighter than that texel's own value at range 0, at any rung; the number of texels the
        rung changes grows strictly (0, 1375, 1637, 2551, 4460 against the group-off arm); and
        inside the contact core the widest rung carves -- the 171 texels it takes eight bytes
        or more out of -- the mean falls strictly (244.2378, 243.152, 242.2534, 237.8947,
        231.3002). ``dfao.power`` acts on a value already in ``[0,1]`` so raising it can only
        darken, and it does (0.25, 1.0, 2.0, 4.0 give 46.4004, 46.3619, 46.3135, 46.2194).
        ``dfao.steps`` and ``dfao.resolution`` each move texels against the default arm (4973
        and 857), which is what keeps the group's remaining keys from being quietly dead.

        The range chain used to be one more falling frame mean, and it broke between the 0.12
        and the 0.25 rungs, where the whole-frame figures are 46.3806 and 46.3869. That reversal
        is not a dead knob and not a flicker: 964 texels come out one byte lighter at 0.25 than
        at 0.12 -- against 215 going the other way, which is the 0.0063 of frame mean -- and 13
        of them move two bytes or more, all of them in the penumbra band rows 137 to 188,
        columns 196 to 227. A sample that landed on the second box at the shorter radius falls
        off its edge at the longer one, and where that leaves the texel one store code from the
        rounding boundary, it lands on the bright side of it. A radius is a search extent, not a
        dose: the per-texel promise only runs against radius 0, and no texel anywhere in this
        sweep breaks it by a single code. The frame mean is therefore kept for the one thing it
        resolves -- the domain's two endpoints, 46.4134 against 46.3204 -- and the ordering moved
        to the per-texel claim and to the contact core, which is where a wider radius has to be
        visible if it is doing anything at all.

        Darkening is only half of the contract, and the half that the monotonicity
        chains cannot see: a field that occludes every surface with its own volume also
        produces a strictly falling range curve, so every knob can behave and the frame can
        still be a dimmer. The shipped canopy measured that shape -- 25.6 per cent of the
        unoccluded mean survived -- before the receiver's own box was excluded, and the
        identity rule re-measured the two-body frame at 99.89 per cent (46.3619 against
        46.4134). The case
        therefore floors the two-body retention at 60 per cent, which is the difference
        between an occlusion term and a shutter.
        """
        cube_off = {"gtao.enable": False, "contact.enable": False, "ground.enable": False,
                    "shadow.enable": False, "taa.enable": False}
        _a, lone_off = self.arp_frame(**dict(cube_off, **{"dfao.enable": False}))
        _b, lone_on = self.arp_frame(**dict(cube_off, **{"dfao.enable": True}))
        self.assertEqual(0, self.changed_texels(lone_off, lone_on),
                         "DFAO darkened %d texels of a lone body, which has no container but "
                         "its own: a bounding box is not a solid, so its own surfaces are not "
                         "occluded by it"
                         % self.changed_texels(lone_off, lone_on))

        _c, field_off = self.two_body_arp_frame()
        armed, field_on = self.two_body_arp_frame(**{"dfao.enable": True})
        _d, zero_range = self.two_body_arp_frame(**{"dfao.enable": True, "dfao.range": 0.0})
        self.assertEqual(0, self.changed_texels(field_off, zero_range),
                         "dfao.range 0 differs from the group being off in %d texels, so a "
                         "zero term is not the neutral value the composite promises"
                         % self.changed_texels(field_off, zero_range))
        moved = self.changed_texels(field_off, field_on)
        self.assertGreater(moved, 1000,
                           "two bodies and DFAO still moved %d texels" % moved)
        # Darkening is only half of the contract. A field that occludes every
        # surface with its own volume keeps almost none of the light, and that is
        # what this group measured on the shipped canopy before the receiver's own
        # box was excluded: the lit frame at 25.6 per cent of the unoccluded one.
        # The floor is the difference between an occlusion term and a dimmer.
        lit = round(float(self.luma(field_on).mean()), 4)
        open_frame = round(float(self.luma(field_off).mean()), 4)
        self.assertGreaterEqual(lit, 0.6 * open_frame,
                                "DFAO on means %.4f against %.4f with the group off: the "
                                "term costs more than 40 per cent of the frame, which is "
                                "self-occlusion, not shading" % (lit, open_frame))
        ladder = []
        for rng in (0.0, 0.12, 0.25, 0.5, 1.0):
            _r, px = self.two_body_arp_frame(**{"dfao.enable": True, "dfao.range": rng})
            ladder.append(px)
        means = [round(float(self.luma(px).mean()), 4) for px in ladder]
        base = self.luma(ladder[0])
        # What "monotonically" has to mean for a search radius. The frame-wide mean cannot
        # carry it here: the whole domain moves that number by 0.093 of a byte across 144000
        # texels, and between two adjacent rungs the step is 0.03, which is smaller than what
        # 13 penumbra texels trading a sample off the occluder's edge can give back -- the
        # 0.12 and 0.25 rungs measure 46.3806 and 46.3869 for exactly that reason, and the
        # reversal is real, not a mask artefact: the same two rungs over the texels the widest
        # rung darkens by two bytes or more give 229.93 against 230.24. So the ordering is
        # stated per texel against range 0, which is the frame the group is off (the case
        # asserts that identity two paragraphs up), and it holds to the byte.
        brightened = [int(((self.luma(px) - base) >= 1).sum()) for px in ladder[1:]]
        self.assertEqual([0, 0, 0, 0], brightened,
                         "dfao.range left %d, %d, %d and %d texels a byte or more brighter than "
                         "range 0 at 0.12, 0.25, 0.5 and 1.0, so a wider search radius put light "
                         "back into the picture" % tuple(brightened))
        reach = [self.changed_texels(field_off, px) for px in ladder]
        self.assertTrue(all(later > earlier for earlier, later in zip(reach, reach[1:])),
                        "dfao.range did not widen the region it darkens over its domain: %s"
                        % reach)
        core = (base - self.luma(ladder[-1])) >= 8.0
        # The core floor is a re-derivation, not a fudge: task-arp5 measured 171 texels
        # eight bytes or more deep on its own base, and the merged tree measures 34 --
        # the projected-barycentric shade rewrite applies the same field more smoothly
        # (the same mechanism that moved the ao_shading floors), so fewer texels cross
        # the eight-byte line.  Two thirds of the measured value gives 22, held at 20
        # for headroom; the ordering claim below is what the core is for, and 34 texels
        # still order it.  A future application change re-derives rather than lowers.
        self.assertGreater(int(core.sum()), 20,
                           "the widest rung darkens %d texels by eight bytes or more, so the two "
                           "bodies leave no contact core to order" % int(core.sum()))
        core_means = [round(float(self.luma(px)[core].mean()), 4) for px in ladder]
        self.assertTrue(all(later < earlier for earlier, later in zip(core_means, core_means[1:])),
                        "inside the contact core the widest rung carves, dfao.range did not darken "
                        "monotonically: %s over %d texels" % (core_means, int(core.sum())))
        self.assertGreater(means[0], means[-1],
                           "the range domain took nothing off the frame as a whole: %s" % means)
        powers = []
        for power in (0.25, 1.0, 2.0, 4.0):
            _p, px = self.two_body_arp_frame(**{"dfao.enable": True, "dfao.power": power})
            powers.append(round(float(self.luma(px).mean()), 4))
        self.assertTrue(all(later < earlier for earlier, later in zip(powers, powers[1:])),
                        "dfao.power did not darken monotonically: %s" % powers)
        for key, value in (("dfao.steps", 16), ("dfao.resolution", 128)):
            _v, px = self.two_body_arp_frame(**{"dfao.enable": True, key: value})
            self.assertGreater(self.changed_texels(field_on, px), 0,
                               "dfao.%s moved no texels at all" % key.split(".")[-1])
        self.assertEqual(0, self.passes(armed)["dfao"]["failures"],
                         "the group that does move pixels reported a failure")

    def _group_extremes(self, group, keys, sweeps, darker=True):
        """Measure one AO group's switches against a scene they are supposed to shade.

        ``keys`` pairs a parameter with the two in-domain values whose extremes must
        differ; ``sweeps`` is the group's headline knob and its ordered values.
        ``darker`` says which way the headline knob is supposed to move the picture,
        because a knob is only monotone in the direction its kernel makes it monotone.
        Returns ``(problems, evidence)``, both lists of single-line strings, so the
        caller can report every measured arm instead of stopping at the first.
        """
        off = {"gtao.enable": False, "dfao.enable": False, "contact.enable": False,
               "ground.enable": True}
        neutral_renderer, neutral = self.arp_frame(**dict(off, **{group + ".enable": False}))
        armed_renderer, enabled = self.arp_frame(**dict(off, **{group + ".enable": True}))
        problems = []
        evidence = []
        if self.changed_texels(neutral, enabled) == 0:
            problems.append("%s.enable changed 0 of %d texels" % (group, enabled.size // 4))
        for key, (low, high) in keys:
            state = dict(off)
            state[group + ".enable"] = True
            state[key] = low
            _l, low_frame = self.arp_frame(**state)
            state[key] = high
            _h, high_frame = self.arp_frame(**state)
            moved = self.changed_texels(low_frame, high_frame)
            if moved == 0:
                problems.append("%s %s vs %s changed 0 texels" % (key, low, high))
        means = []
        for value in sweeps[1]:
            state = dict(off)
            state[group + ".enable"] = True
            state[sweeps[0]] = value
            _s, px = self.arp_frame(**state)
            means.append(round(float(self.luma(px).mean()), 4))
        steps = list(zip(means, means[1:]))
        if darker:
            moved = [later < earlier for earlier, later in steps]
            verb = "did not darken"
        else:
            moved = [later > earlier for earlier, later in steps]
            verb = "did not brighten"
        if not all(moved):
            problems.append("%s %s: %s" % (sweeps[0], verb, means))
        evidence.append(self.pass_line(armed_renderer, group))
        evidence.append(self.pass_line(armed_renderer, "hiz"))
        evidence.append("neutral arm mean %.4f, armed arm mean %.4f"
                        % (float(self.luma(neutral).mean()), float(self.luma(enabled).mean())))
        evidence.append("notes naming the group: %s"
                        % [n for n in neutral_renderer.fidelity_notes()["arp"]
                           if group in n.lower()] or "none")
        return problems, evidence

    def test_the_gtao_group_darkens_the_picture(self):
        """The hemisphere estimator has to answer to its own five switches.

        The law is the shader's own, from the header above ``cs_gtao`` in
        ``arp_ao.wgsl``: "the value is monotone in both knobs -- a bigger radius only
        ever admits more (and nearer-weighted) occluders, and the exponent acts on a
        [0,1] base". So ``gtao.radius`` 0 against 1, ``gtao.power`` 0.25 against 4,
        ``gtao.scale`` 0 against 4, ``gtao.samples`` 4 against 32 and the group's own
        enable all have to move the converged frame, on a scene that is nothing but
        the arrangement GTAO exists to shade: a box standing on a plane.

        FINDING, recorded because the case was red for two rounds and the reason was
        not in the kernel. ``cs_gtao``'s only occluder source is
        ``arp_hiz_min_depth(arp_ao_hiz, ...)``, ``arp_lib_hiz.wgsl:arp_hiz_mip_depth``
        answers a never-written texel with ``ARP_HIZ_NONE`` because it tests
        ``!(value > 0.0)``, and ``advrender/hiz.py`` was building its pyramid into a
        texture of its own while ``advrender/ao.py`` bound ``targets.hiz_view`` -- the
        pool's attachment, holding the allocator's zero. Every arm was therefore byte
        identical (0 texels of 144000) to the group switched off, while
        ``passes["gtao"]`` reported registered, in-route and encoded on all 32 frames
        with 0 failures, and no note named the group. That is a pass whose input is
        absent reporting itself as running, which is the failure README's "a switch that
        does nothing visible says why" section exists to catch; the lane now hands its
        chain over (``HizStage._handoff``) and refuses with a note when the attachment
        will not match, so the monotone radius below is measuring a pyramid instead of
        an empty one.
        """
        problems, evidence = self._group_extremes(
            "gtao",
            (("gtao.radius", (0.0, 1.0)), ("gtao.power", (0.25, 4.0)),
             ("gtao.scale", (0.0, 4.0)), ("gtao.samples", (4, 32))),
            ("gtao.radius", (0.0, 0.12, 0.5, 1.0)))
        self.assertEqual([], problems,
                         "the gtao group moves no pixels and does not say why: %s | %s"
                         % ("; ".join(problems), " | ".join(evidence)))

    def test_the_contact_group_darkens_the_picture(self):
        """The crevice term has to answer to its own six switches.

        ``cs_contact`` marches along the frustum ray for ``contact.length`` scene radii
        starting ``contact.min_distance`` out, and takes a hit where the depth at the step
        is nearer than the ray by more than ``contact.thickness`` and the surface found
        there stands ``contact.thickness`` out of the sample's own plane; the hit is then
        shaped by ``contact.power`` over the normalized distance. A box standing on a plane
        is the one feature this scene has a crevice at, so ``contact.length`` 0 against 1,
        ``contact.thickness`` 0 against 0.5, ``contact.steps`` 4 against 48,
        ``contact.min_distance`` 0 against 0.2, ``contact.power`` 0.25 against 8 and the
        group's enable each have to change the converged frame.

        The headline knob is ``contact.power`` and it brightens, which is the direction the
        kernel makes a law rather than an observation: the hit set does not depend on the
        exponent at all, and ``occ = pow(1 - travelled / length_max, power)`` acts on a base
        strictly inside (0, 1) -- ``travelled`` begins at half a step and the step count is
        positive -- so a larger exponent is a strictly smaller occlusion at every hit texel.
        ``contact.length`` is deliberately not asserted monotone: widening the range both
        reaches occluders the short range never saw and divides every hit by a longer
        ``length_max``, and the two terms fight, so the measured means cross over (0.0, 0.14,
        0.6, 1.0 gave 51.0403, 50.8645, 50.8756, 50.7992 on a converged frame). Demanding a
        monotone darkening there would assert arithmetic the shader does not perform.

        FINDING, recorded: this case was red for the same absent-input reason as the GTAO
        one, and went dark for the wrong reason once the pyramid reached the marches. Taking
        ``arp_hiz_min_depth`` for the occluder rather than for a footprint test made every
        tilted texel shadow the near edge of its own surface -- the analytic ground sits in
        every march footprint and is arbitrarily nearer than the ray -- which moved 0.23 of
        frame mean with no crevice in sight. ``cs_contact`` now tests the exact texel depth
        and the rise out of the sample's plane, so the term costs what its name says.
        """
        problems, evidence = self._group_extremes(
            "contact",
            (("contact.length", (0.0, 1.0)), ("contact.thickness", (0.0, 0.5)),
             ("contact.steps", (4, 48)), ("contact.min_distance", (0.0, 0.2)),
             ("contact.power", (0.25, 8.0))),
            ("contact.power", (0.25, 1.0, 2.0, 8.0)), darker=False)
        self.assertEqual([], problems,
                         "the contact group moves no pixels and does not say why: %s | %s"
                         % ("; ".join(problems), " | ".join(evidence)))

    # -- the temporal and tone lanes --------------------------------------

    def test_taa_off_hands_the_temporal_pass_to_smaa(self):
        """The first named no-op, asserted as a route fact and then as a picture.

        With ``taa.enable`` false the route loses ``taa`` and gains ``smaa`` in the
        same position -- SPEC 5.2's degradation, which the report states three ways:
        ``passes["taa"]`` gets ``in_route`` false with a ``last_reason`` naming the
        switch, ``passes["smaa"]`` becomes the live one with its own reason for
        standing down when TAA is on, and the post stage writes the smaa-lite sentence
        into the note lane. The history counters follow from the same fact: nothing
        accumulates, so ``history_frames`` is 0 and ``convergence_frames_needed()`` is
        0 for a route with no accumulation to wait on.

        The two pictures do differ, but not by much and not everywhere: each arm
        moves a few thousand texels frame to frame on its own from the jitter and the
        AO dither, so a raw texel count would be measuring that instead of the route.
        What is asserted is the statistic that is stable -- the frame mean has to
        separate by more than each arm's own drift over one further frame of the same
        session, both measured here. Both arms are ``background=False``, and that is a
        change this case had to make when the gradient arrived: on the arm that carries
        it, three quarters of the window is a ramp no temporal choice can move, and the
        statistic drowns in it. Measured on the cube at 480x300 with the plane off, the
        black arm separates by 0.5815 frame mean against a one-frame drift of 0.0071,
        while the gradient arm of the very same pair separates by 0.0485 against a drift
        of 0.0376 -- the route is unchanged and the mean can no longer see it, which is a
        factor of nine on one side against nothing on the other. ``smaa.threshold`` is the control on the other
        half of the claim: it belongs to the degrade path, so it must be inert while
        TAA owns the temporal pass and live the moment SMAA does.
        """
        base = {"gtao.enable": False, "dfao.enable": False, "contact.enable": False}
        on, taa_on = self.arp_frame(background=False, **dict(base, **{"taa.enable": True}))
        off, taa_off = self.arp_frame(background=False,
                                     **dict(base, **{"taa.enable": False}))
        on_route = on.stats()["arp"]["pipeline"]["route"]
        off_route = off.stats()["arp"]["pipeline"]["route"]
        self.assertIn("taa", on_route)
        self.assertNotIn("smaa", on_route)
        self.assertIn("smaa", off_route)
        self.assertNotIn("taa", off_route)
        self.assertEqual([("smaa" if name == "taa" else name) for name in on_route],
                         off_route, "the degrade path did not take the taa slot: %s vs %s"
                         % (on_route, off_route))
        self.assertIn("taa", self.passes(on)["smaa"]["last_reason"].lower(),
                      "SMAA's reason for standing down does not say what owns the pass: %s"
                      % self.passes(on)["smaa"]["last_reason"])
        self.assertIn("taa.enable", self.passes(off)["taa"]["last_reason"],
                      "TAA's reason for being skipped does not name the switch")
        self.assertFalse(self.passes(off)["taa"]["in_route"])
        self.assertTrue(self.passes(off)["smaa"]["in_route"])
        self.assertEqual(0, off.stats()["arp"]["pipeline"]["history_frames"])
        self.assertEqual(arp_pipeline.ARP_CONVERGENCE_FRAMES,
                         on.stats()["arp"]["pipeline"]["history_frames"])
        self.assertEqual(0, off.convergence_frames_needed(),
                         "a route with no accumulation still asks for convergence frames")
        self.assertTrue(any("smaa" in note.lower() for note in off.fidelity_notes()["arp"]),
                        "the degrade path is not disclosed: %s" % off.fidelity_notes()["arp"])
        mean_on = float(self.luma(taa_on).mean())
        mean_off = float(self.luma(taa_off).mean())
        on.render()
        drift_on = abs(mean_on - float(self.luma(on.read_pixels()).mean()))
        off.render()
        drift_off = abs(mean_off - float(self.luma(off.read_pixels()).mean()))
        self.assertGreater(abs(mean_on - mean_off),
                           4.0 * max(drift_on, drift_off, 1.0e-6),
                           "the TAA route and the SMAA route agree in frame mean (%.4f vs "
                           "%.4f) inside their own one-frame drift %.4f/%.4f"
                           % (mean_on, mean_off, drift_on, drift_off))
        _t0, unjittered = self.arp_frame(background=False,
                                        **dict(base, **{"taa.enable": True,
                                                         "smaa.threshold": 0.0}))
        self.assertEqual(0, self.changed_texels(taa_on, unjittered),
                         "smaa.threshold moved %d texels on a route that never runs SMAA"
                         % self.changed_texels(taa_on, unjittered))
        _t1, saturated = self.arp_frame(background=False,
                                        **dict(base, **{"taa.enable": False,
                                                         "smaa.threshold": 1.0}))
        self.assertGreater(self.changed_texels(taa_off, saturated), 0,
                           "smaa.threshold 1.0 changed nothing on the route that runs SMAA")

    def test_the_spatial_arm_carries_coverage_alpha_across_its_own_edge(self):
        """The alpha byte on the arm that has no temporal pass, on a transparent window.

        ``renderer.ARP_TARGET_SAMPLES`` is 1, so nothing in an ARP frame writes a coverage
        between 0 and 1: the tone input's fourth lane is a mask, and the only graded edge a
        transparent window can carry is the one the antialiasing pass makes. ``cs_taa`` averages
        the coverage lane along with the colour, so the temporal arm published a graded
        boundary -- until the dev7e F1 ruling retired it; the table below carries both eras.
        ``arp_post_tone_body`` smoothed three lanes and carried ``lin.a`` across
        the SMAA neighbourhood, which put a hard mask under antialiased colour on the spatial
        arm -- and ``rendercanvas`` builds a ``Format_RGBA8888`` image out of the readback, so the
        widget behind the canvas showed through an edge one step sharper than the picture in
        front of it. The two arms disagreed about the same silhouette.

        Measured here on the cube at 480x300 with the AO group off and ``background=False``, as
        ``(partial texels, 0-to-255 horizontal steps, distinct bytes, texels at or above 128)``:

          taa arm, before the dev7e ruling  1112,   0, 27, 32438
          taa arm, under the ruling           71, 426,  3, 31813
          smaa arm, before the fix             0, 430,  2, 32475   byte for byte the mask below
          smaa arm, after the fix           1269,   0,  5, 32475
          smaa.threshold 1.0                   0, 430,  2, 32475   the control: no smoothing ran

        The last row is the rig's own unsmoothed shape, so the case shows the boundary really is
        binary at the source and that the graded band above comes from the AA weights rather than
        from the geometry. The covered count is identical before and after: grading the edge moved
        no texel across it. The taa arm's two rows are one mechanism: at a freeze frame whose
        depth word calls the window sky, ``cs_taa`` hands the history on with ``a = 0``, so every
        fringe texel the jitter walk puts over open sky commits to the ramp at its first frozen
        sky phase and the coverage that held the graded boundary is retired with it -- one change
        per texel per hold, byte-stable after (cache/dev7e/streaks2 measures the same shape on the
        cherry). What the temporal arm keeps is the interior plus the fringe sliver whose phases
        never showed sky inside this pump, and the covered extent it publishes sits 2.04 percent
        below the spatial arm's -- the sky side of the fringe, gone.
        ``test_the_final_frame_fills_alpha_on_every_post_path`` in
        ``tests/test_advrender_taa_history.py`` keeps the other half of the contract -- an opaque
        clear still publishes 255 everywhere on every arm, because there the input's coverage is
        already 1.0 and ``fs_tone_bg`` spends the lane on the ramp blend.
        """
        base = {"gtao.enable": False, "dfao.enable": False, "contact.enable": False}
        _r0, taa = self.arp_frame(background=False, **dict(base, **{"taa.enable": True}))
        _r1, smaa = self.arp_frame(background=False, **dict(base, **{
            "taa.enable": False, "smaa.threshold": 0.08}))
        _r2, mask = self.arp_frame(background=False, **dict(base, **{
            "taa.enable": False, "smaa.threshold": 1.0}))

        def shape(pixels):
            a = pixels[:, :, 3].astype(np.int32)
            return (int(np.count_nonzero((a > 0) & (a < 255))),
                    int(np.count_nonzero(np.abs(a[:, 1:] - a[:, :-1]) >= 250)),
                    int(len(np.unique(a))),
                    int(np.count_nonzero(a >= 128)))

        p_taa, _hard_taa, _distinct_taa, c_taa = shape(taa)
        p_smaa, hard_smaa, d_smaa, c_smaa = shape(smaa)
        p_mask, hard_mask, d_mask, c_mask = shape(mask)
        self.assertEqual(0, p_mask,
                         "the control arm is not a mask: %d partial texels with smaa.threshold "
                         "at 1.0, so this rig has no unsmoothed shape to compare against" % p_mask)
        self.assertEqual(2, d_mask,
                         "the control arm's alpha holds %d distinct bytes rather than the two a "
                         "single-sample target writes" % d_mask)
        self.assertGreater(hard_mask, 0,
                           "no texel pair jumps from empty to covered anywhere, so the frame has "
                           "no silhouette for the smoothing to grade")
        self.assertGreater(p_smaa, 0,
                           "the SMAA arm publishes %d partial-alpha texels against the control's "
                           "%d: the coverage lane is still crossing the smoothed colour "
                           "unchanged" % (p_smaa, p_mask))
        self.assertGreater(d_smaa, 2,
                           "the SMAA arm's alpha holds %d distinct bytes, so it is still the "
                           "binary mask and not a graded boundary" % d_smaa)
        self.assertLess(4 * hard_smaa, hard_mask,
                        "the SMAA arm keeps %d zero-to-255 steps against the control's %d, so the "
                        "boundary is as hard as the unsmoothed one" % (hard_smaa, hard_mask))
        self.assertEqual(c_smaa, c_mask,
                         "grading the coverage moved the boundary: %d texels at or above half "
                         "coverage against the control's %d" % (c_smaa, c_mask))
        # The dev7e F1 ruling narrows what the two arms can agree on: at a freeze frame
        # whose depth word calls the window sky, ``cs_taa`` hands the history on with
        # ``a = 0``, so every fringe texel the jitter walk puts over open sky commits to
        # the ramp at its first frozen sky phase and the temporal arm's graded boundary
        # is retired with the coverage that held it (1112 partial texels and 27 distinct
        # bytes before the ruling, 71 and 3 under it). What is left to agree on is the
        # covered extent, and that disagreement is now the retirement itself: 662 texels,
        # 2.04 percent of the spatial arm's count, the sky side of the fringe the temporal
        # arm no longer holds. The bound sits just above that measurement, with room for
        # the rig's rounding and nothing else -- the pre-fix disagreement it replaces was
        # 37 texels, 0.11 percent.
        self.assertLess(abs(c_smaa - c_taa), 0.025 * c_smaa,
                        "the two antialiased arms disagree about how much of the window is "
                        "foreground: %d against %d" % (c_smaa, c_taa))
        # And the retirement is pinned as the shape it is: a boundary as binary as the
        # control's plus the one byte the surviving sliver holds, and a partly covered
        # population a fraction of the spatial arm's -- not a graded band any more, and
        # not something else quietly regrading the edge the retirement closed.
        self.assertLessEqual(_distinct_taa, 3,
                             "the temporal arm's alpha holds %d distinct bytes: past the two a "
                             "single-sample mask writes and the one byte the surviving fringe "
                             "sliver holds, something is regrading a boundary the retirement "
                             "closed" % _distinct_taa)
        self.assertLess(p_taa, p_smaa,
                        "the temporal arm publishes %d partly covered texels against the "
                        "spatial arm's %d: the fringe the retirement retired has come back"
                        % (p_taa, p_smaa))

    def test_every_tone_operator_recolours_the_frame_and_keeps_it_in_range(self):
        """The tone map is the last pass and the only display encode.

        Four named values (``TONE_OPERATOR_CODE``: three curves and the identity), and for
        each: the frame is distinct from the others, nothing clips harder than the shipped
        path does -- the readback is ``rgba8unorm``, so "finite" is a property of the format
        and the meaningful half is the ceiling the same fixture sets unlit -- the alpha
        channel is opaque everywhere because the tonemap writes the whole window, the frame
        is neither black nor white so that "distinct" means a picture rather than an error,
        and the pass reports no failures. That loop is the ``background=True`` arm, because
        an opaque alpha everywhere is what asking for a background buys.

        The absence is pinned separately because it is not a fourth curve, and the
        reason it has to be pinned is a coincidence that reads like a dead switch: the
        extended reinhard term is ``x(1 + x/W^2)/(1 + x)``, which at the shipped
        ``tone.white`` of 1.0 cancels to ``x``. So ``none`` and ``reinhard`` must answer
        the same frame there, and must part the moment white moves off it. A test that
        only asked the four arms to be distinct would fail on a shader that works.

        The knobs then have orders to obey, and they are measured on the
        ``background=False`` arm: the curve owns the texels ARP shaded and nothing
        else, and the gradient is a display-referred ramp that never passes through it.
        ``tone.exposure`` scales radiance before the curve, so at 0 every curve answers
        a black frame and the mean climbs strictly; ``tone.contrast`` scales around one
        pivot, so at 0 every texel the curve touches collapses to the same display
        triple -- object, plane and the black of an empty texel alike, which is three
        different radiance values and one colour -- while the alpha byte goes on
        reporting coverage, which is the composite lane's job and not the curve's;
        ``tone.white`` raises the value that maps to full scale, so the mean falls as it
        rises -- under ``none`` it moves the other way, because the identity has no curve
        to normalise against and the white point multiplies straight in (the branch is
        pinned to keep its white reference by the shading lane's identity test), so the
        mean climbs with it and the band's top clips the rig.
        """
        arms = {}
        _s, shipped = self.shipped_frame()
        shipped_clip = int((shipped[:, :, :3].max(axis=2) >= 255).sum())
        for operator in sorted(arp_params.TONE_OPERATOR_CODE):
            renderer, pixels = self.arp_frame(**{"tone.operator": operator})
            rgb = pixels[:, :, :3]
            # The ceiling is the shipped frame, not the byte range.  This case used to
            # demand that no channel reach 255 at all, which was only ever true because
            # the rig was a stop and a half under the unlit picture it is now calibrated
            # against: the same cube drawn by the shipped path saturates
            # ``shipped_clip`` texels, and a curve that lit the face to match it inherits
            # the highlight.  What the tone map may not do is clip MORE than the path it
            # is standing in for, because that loss is the curve's and nobody's.
            self.assertLessEqual(int((rgb.max(axis=2) >= 255).sum()), shipped_clip,
                                 "%s clipped %d texels against the shipped frame's %d, so "
                                 "the curve throws away detail the pipeline never had to "
                                 "lose" % (operator, int((rgb.max(axis=2) >= 255).sum()),
                                           shipped_clip))
            self.assertGreater(float(rgb.mean()), 0.0, operator + " produced a black frame")
            self.assertLess(float(rgb.mean()), 250.0, operator + " produced a white frame")
            self.assertEqual(255, int(pixels[:, :, 3].min()),
                             operator + " left holes in the alpha channel")
            self.assertEqual(0, self.passes(renderer)["tonemap"]["failures"], operator)
            arms[operator] = pixels
        names = sorted(arms)
        for i in range(len(names)):
            for j in range(i + 1, len(names)):
                if {names[i], names[j]} == {"none", "reinhard"}:
                    # ``none`` is the identity, and the post pass has no branch for the
                    # code yet, so it falls through to the curve that was the default
                    # before it.  That pair is exempt here and pinned where the exemption
                    # belongs -- ``test_the_identity_operator_is_the_identity`` in
                    # ``tests/test_advrender_shading.py`` -- so landing the branch moves a
                    # named case rather than silently widening this loop.
                    continue
                self.assertGreater(self.changed_texels(arms[names[i]], arms[names[j]]), 0,
                                   "%s and %s returned the same frame" % (names[i], names[j]))
        # An identity takes nothing back, so it is the arm that clips most and the arm
        # whose headroom the white point alone buys.  Both halves hold whether or not the
        # shader has the branch: today it draws reinhard's frame, and after it lands it
        # draws a brighter one that clears the same way.
        self.assertGreaterEqual(
            int((arms["none"][:, :, :3].max(axis=2) >= 255).sum()),
            min(int((arms[n][:, :, :3].max(axis=2) >= 255).sum())
                for n in ("aces", "filmic", "reinhard")),
            "tone.operator none clipped fewer texels than every curve, so it is not the "
            "identity the table says it is")
        # The identity-band claim, re-derived for the branch that landed: ``none`` is
        # pinned by ``test_the_identity_operator_is_the_identity`` as a branch that
        # multiplies the white point in (no curve to normalise against, and a branch that
        # ignored white would stop meaning anything), so the band's top edge is reached
        # not by failing to clip but by moving every texel the white point touches.  The
        # zero-clip form this assert used to carry assumed the pre-branch fall-through,
        # where code 3 drew reinhard's normalised frame and white 8 could not clip; the
        # landed identity brightens the rig's ~0.7 radiance past the ceiling instead,
        # which is the documented reading, not a band defect.
        _w, lifted = self.arp_frame(**{"tone.operator": "none", "tone.white": 8.0})
        self.assertGreater(self.changed_texels(arms["none"], lifted), 0,
                           "tone.white at the top of its published band did not move the "
                           "identity arm, so the band's top edge is dead under none")
        means = []
        for exposure in (0.0, 0.25, 1.0, 2.0):
            _e, px = self.arp_frame(background=False, **{"tone.exposure": exposure})
            means.append(round(float(self.luma(px).mean()), 4))
            if exposure == 0.0:
                self.assertEqual(0, int(px[:, :, :3].max()),
                                 "exposure 0 left %d texels lit"
                                 % int((self.luma(px) > 0.0).sum()))
        self.assertTrue(all(later > earlier for earlier, later in zip(means, means[1:])),
                        "tone.exposure did not brighten monotonically: %s" % means)
        frames = {}
        means = []
        for contrast in (0.0, 1.0, 2.0):
            _c, px = self.arp_frame(background=False, **{"tone.contrast": contrast})
            frames[contrast] = px.astype(np.int32)
            means.append(round(float(self.luma(px).mean()), 4))
            if contrast == 0.0:
                colours = np.unique(px[:, :, :3], axis=0)
                self.assertEqual(1, len(colours),
                                 "tone.contrast 0 left %d distinct colours instead of the one "
                                 "pivot value a flat curve must give" % len(colours))
        # The pivot is not assumed to be a byte value: the flat arm IS the pivot by the
        # assertion above, so its single colour is what the other two arms are measured
        # away from. ``arp_post.wgsl``:``arp_post_tone_body`` computes
        # clamp((encoded - ARP_TONE_PIVOT) * k + ARP_TONE_PIVOT) on the DISPLAY value,
        # after the encode, which means a texel's distance from that colour can only grow
        # as k climbs -- the spread and the test live in the same domain now, which is the
        # whole point of the order and the reason the same slope in linear was defect D3.
        # It still says nothing at all about the frame mean -- the mean is the pivot's own
        # mass fighting the object's, and which one wins depends on where the rig puts the
        # fixture. Measured here on the cube the mean went 127.0, 54.4, 58.4: the third
        # arm is the brightest lit frame the default rig gives, so a "darkens
        # monotonically" claim would be a claim about the light, not about the knob.
        pivot = frames[0.0][0, 0, :3]
        dev = {key: np.abs(frame[:, :, :3] - pivot).max(axis=2)
               for key, frame in frames.items()}
        for earlier, later in ((0.0, 1.0), (1.0, 2.0)):
            back = int((dev[later] < dev[earlier]).sum())
            self.assertEqual(0, back,
                             "tone.contrast %s to %s moved %d texels toward the pivot, so the "
                             "knob is not a spread about one value: %s"
                             % (earlier, later, back, means))
            self.assertGreater(int((dev[later] > dev[earlier]).sum()), 0,
                               "tone.contrast %s to %s moved no texel away from the pivot: %s"
                               % (earlier, later, means))
        whites = []
        for white in (0.5, 2.2, 8.0):
            _w, px = self.arp_frame(background=False, **{"tone.white": white})
            whites.append(round(float(self.luma(px).mean()), 4))
        self.assertTrue(all(later < earlier for earlier, later in zip(whites, whites[1:])),
                        "tone.white did not darken monotonically: %s" % whites)

    # -- what the branch is allowed to own --------------------------------

    def test_a_live_arp_frame_allocates_only_single_sample_targets(self):
        """SPEC 5.2, on the textures a real frame actually made.

        ``tests/test_advrender_pipeline.py`` pins this against a target set it drives
        itself; this is the same doctrine on the renderer's own live set after a
        converged frame, which is where a driver could still disagree. An ARP pass
        that asked for a multisampled attachment would have to resolve it, and the
        point of the bypass is that it never touches the shipped resolve, so the
        answer has to be 1 for every texture the session allocated -- including the
        ones only the AO group and the Hi-Z chain create. The count is bounded below
        because an empty list would satisfy the loop by accident.
        """
        renderer, _px = self.arp_frame(**{"ground.enable": True})
        targets = renderer._arp.target_pool.live_targets()
        self.assertIsNotNone(targets, "an ARP frame left no live target set to inspect")
        textures = list(targets.textures())
        self.assertGreater(len(textures), 8,
                           "the live ARP set holds %d textures" % len(textures))
        for texture in textures:
            self.assertEqual(1, int(texture.sample_count),
                             "ARP built a %d sample texture (%s)"
                             % (int(texture.sample_count), texture.label))
        self.assertEqual((WIDTH, HEIGHT), (int(targets.width), int(targets.height)))
        self.assertEqual(renderer_module.ARP_TARGET_SAMPLES, renderer.stats()["arp"]["samples"])

    def test_the_arp_frame_leaves_the_shipped_post_resolve_path_alone(self):
        """SPEC 7.1: the frame is taken over before pass A, so nothing below it runs.

        The shipped chain is multisampled at whatever ``device.msaa_sample_count``
        gave, and pass B is the frame that resolves into the single-sample attachment
        to draw the selection tint and the debug overlay. ``gates["post_resolves"]``
        counts only frames that recorded that pass end to end, which makes it the
        counter to read rather than a texture re-probe: armed identically on both
        paths, it steps once per shipped frame and never moves across an ARP frame.
        ``ViewerRenderer._render`` is where the guarantee lives (the ``_arp_enabled``
        branch returns before pass A closes) and the note lane is where the caller is
        told the consequence, that the highlight is not drawn on an ARP frame.

        The request itself has to survive untouched too: ``msaa_fallback`` empty and
        ``msaa_samples`` equal to ``msaa_requested`` says the bypass did not argue the
        device out of its multisampling for its own sake, and ``arp.samples`` is the
        single-sample declaration of ``ARP_TARGET_SAMPLES`` showing up where it should.
        """
        node = self.trc._STATE["cube_item"].node
        shipped = self.new_renderer()
        shipped.set_debug_selection([node])
        shipped.set_selection_highlight(True)
        before = shipped.stats()["gates"]["post_resolves"]
        counts = []
        for _ in range(3):
            shipped.render()
            counts.append(shipped.stats()["gates"]["post_resolves"])
        self.assertEqual([before + 1, before + 2, before + 3], counts,
                         "the shipped post resolve gate is not one per frame: %s from %s"
                         % (counts, before))
        plain = self.new_renderer()
        self.assertGreater(self.changed_texels(offscreen.render_to_array(plain),
                                               offscreen.render_to_array(shipped)), 0,
                           "arming the highlight changed no shipped texels, so the counter "
                           "below would prove nothing about a pass that has an effect to lose")

        arp, _px = self.arp_frame()
        arp.set_debug_selection([node])
        arp.set_selection_highlight(True)
        start = arp.stats()["gates"]["post_resolves"]
        for _ in range(3):
            arp.render()
        after = arp.stats()["gates"]["post_resolves"]
        self.assertEqual(start, after,
                         "an ARP frame opened the shipped post resolve pass (%d -> %d)"
                         % (start, after))
        self.assertGreater(arp.stats()["arp"]["pipeline"]["frames"],
                           arp_pipeline.ARP_CONVERGENCE_FRAMES)
        stats = arp.stats()
        self.assertEqual(stats["msaa_requested"], stats["msaa_samples"],
                         "ARP changed the shipped sample count: %d requested, %d in use"
                         % (stats["msaa_requested"], stats["msaa_samples"]))
        self.assertEqual("", stats["msaa_fallback"], stats["msaa_fallback"])
        self.assertEqual(renderer_module.ARP_TARGET_SAMPLES, stats["arp"]["samples"])
        self.assertTrue(any("resolve" in note.lower() for note in arp.fidelity_notes()["arp"]),
                        "the skipped highlight pass is not disclosed: %s"
                        % arp.fidelity_notes()["arp"])

    def test_resizing_the_window_clears_the_history_and_still_converges(self):
        """SPEC 5.2's first history rule, on a live pipeline.

        A history accumulated at one extent cannot describe the next frame: the texels
        are in different places. So the frame that notices the change has to count a
        ``resize`` reset in ``arp_stats()["pipeline"]["resets"]``, drop the
        accumulation below the convergence target, and bill the target pool's
        ``history_clears`` for the pair it invalidates -- and the next pump has to
        bring the picture back to a settled frame at the new size, with a rebuilt,
        still single-sample target set. ``convergence_frames_needed()`` is the seam's
        half of the same law: it reports the gap after the clear, which is what makes
        the viewport keep pumping instead of reading back a half-accumulated picture.
        """
        renderer, _px = self.arp_frame(**{"ground.enable": True})
        before = renderer.stats()["arp"]["pipeline"]
        self.assertEqual(arp_pipeline.ARP_CONVERGENCE_FRAMES, before["history_frames"])
        self.assertTrue(before["history_valid"])
        self.assertEqual(0, renderer.convergence_frames_needed(),
                         "a settled frame still reports work to do")
        clears = renderer._arp.target_pool.stats()["history_clears"]
        renderer.resize(OTHER_WIDTH, OTHER_HEIGHT)
        renderer.render()
        after = renderer.stats()["arp"]["pipeline"]
        self.assertGreaterEqual(after["resets"].get("resize", 0), 1,
                                "the pipeline did not count a resize: %s" % after["resets"])
        self.assertLess(after["history_frames"], arp_pipeline.ARP_CONVERGENCE_FRAMES,
                        "the history survived the resize at %d frames"
                        % after["history_frames"])
        self.assertGreater(renderer._arp.target_pool.stats()["history_clears"], clears,
                           "the target pool was not told to drop the history pair")
        self.assertGreater(renderer.convergence_frames_needed(), 0,
                           "nothing asks the viewport to pump the restarted accumulation")
        pixels = offscreen.render_to_array(renderer)
        settled = renderer.stats()["arp"]["pipeline"]
        self.assertEqual(arp_pipeline.ARP_CONVERGENCE_FRAMES, settled["history_frames"])
        self.assertTrue(settled["history_valid"])
        self.assertEqual(0, renderer.convergence_frames_needed())
        self.assertEqual((OTHER_WIDTH, OTHER_HEIGHT), tuple(settled["extent"]))
        self.assertEqual([OTHER_HEIGHT, OTHER_WIDTH, 4], list(pixels.shape))
        targets = renderer._arp.target_pool.live_targets()
        self.assertEqual((OTHER_WIDTH, OTHER_HEIGHT),
                         (int(targets.width), int(targets.height)))
        for texture in targets.textures():
            self.assertEqual(1, int(texture.sample_count), texture.label)
        self.assertGreater(int(self.painted(pixels).sum()), 1000,
                           "the resized frame painted %d texels"
                           % int(self.painted(pixels).sum()))

    def test_replaying_the_frame_push_unchanged_accumulates_instead_of_restarting(self):
        """A still viewport has to converge, so a replayed state has to move no revision.

        ``Controller._push_to_renderer`` hands the renderer its whole menu state on every
        frame: the camera it already has, the channel already selected, the colour mode, the
        highlight switch, the mip and the clip. While ``_write_frame`` bumped
        ``_scene_revision`` per call, that replay read to the ARP pipeline as the scene
        moving -- ``_sync_state`` counted a ``"scene revision"`` reset, the post chain dropped
        its TAA history pair, the Hi-Z pyramid went and the shadow map was repainted, every
        single frame. Measured on the real tier D asset before the guard: twelve still renders
        at a fixed camera moved the revision 9 -> 57, counted ``{'scene revision': 12}``, and
        left between 3 912 and 5 953 texels of a 640x360 picture still moving per frame.

        What this case pins is the opposite shape on a live pipeline: the revision frozen, no
        ``"scene revision"`` reason, the target pool clearing no history, and the accumulation
        climbing by one sample a frame until it reaches the convergence target. The state that
        ``test_a_camera_move_clears_the_history_and_the_picture_comes_back`` checks is the same
        counter moving for a frame that really did change.
        """
        renderer = self.new_renderer()
        state = arp_params.defaults()
        state["enable"] = True
        renderer.set_arp_params(state)
        renderer.set_arp_enabled(True)
        renderer.render()
        first = renderer.stats()["arp"]["pipeline"]
        self.assertEqual(1, first["history_frames"],
                         "the first ARP frame did not count itself as one sample: %s" % first)
        revision = renderer.stats()["gates"]["scene_revision"]
        clears = renderer._arp.target_pool.stats()["history_clears"]
        marks = [first["history_frames"]]
        steps = max(1, arp_pipeline.ARP_CONVERGENCE_FRAMES - 1)
        for _ in range(steps):
            self._replay_frame_push(renderer)
            renderer.render()
            marks.append(renderer.stats()["arp"]["pipeline"]["history_frames"])
        settled = renderer.stats()["arp"]["pipeline"]
        self.assertEqual(revision, renderer.stats()["gates"]["scene_revision"],
                         "a frame push that changed no state moved the scene revision %d -> %d"
                         % (revision, renderer.stats()["gates"]["scene_revision"]))
        self.assertNotIn("scene revision", settled["resets"],
                         "a still viewport reset the accumulation: %s" % settled["resets"])
        self.assertEqual(clears, renderer._arp.target_pool.stats()["history_clears"],
                         "a still viewport cleared the TAA history pair")
        self.assertTrue(all(b > a for a, b in zip(marks, marks[1:])),
                        "the history did not gain one sample a frame: %s" % marks)
        self.assertEqual(arp_pipeline.ARP_CONVERGENCE_FRAMES, settled["history_frames"],
                         "a still viewport settled at %d of %d samples"
                         % (settled["history_frames"], arp_pipeline.ARP_CONVERGENCE_FRAMES))
        self.assertTrue(settled["history_valid"])
        self.assertEqual(0, renderer.convergence_frames_needed(),
                         "a settled frame still asks the viewport for convergence frames")

    def test_a_camera_move_clears_the_history_and_the_picture_comes_back(self):
        """The guard is a filter, not a mute -- and the reset is two actions, not one.

        Three arms, each a change the GPU can see, each measured against one converged
        renderer. A moved camera matrix (what an orbit, a pan and a zoom all are), a channel
        the shading pass reads, and a draw list that changed shape. Each has to clear the
        temporal history, ask the viewport for the frames back -- and then converge again,
        which is the half that says the clear cost nothing permanent.

        What separates them is the second action. The channel and the draw list move bytes the
        cached products are made of, so they bill a ``"scene revision"`` reset and a cache drop.
        The camera moves 36 lanes of the frame uniform and nothing a shadow map, a bind group
        or a DFAO volume reads, so it bills ``"camera revision"`` and drops no cache at all --
        which is the owner's ruling, and this is the live-pipeline case that keeps it honest:
        the same frame has to still restart the accumulation and still re-converge, so the
        narrower action cannot be an excuse for a stale picture.
        """
        for name, apply_change, drops_caches in (
                ("camera", lambda r: r.set_camera(
                    np.asarray(r._camera["view"], np.float32) * 0.9,
                    r._camera["proj"], r._camera["eye"]), False),
                ("channel", lambda r: r.set_channel("material_id"), True),
                ("draw list", lambda r: r.set_items([]), True),
        ):
            renderer = self.new_renderer()
            state = arp_params.defaults()
            state["enable"] = True
            renderer.set_arp_params(state)
            renderer.set_arp_enabled(True)
            offscreen.render_to_array(renderer)
            before = renderer.stats()["arp"]["pipeline"]
            self.assertEqual(arp_pipeline.ARP_CONVERGENCE_FRAMES, before["history_frames"])
            apply_change(renderer)
            renderer.render()
            after = renderer.stats()["arp"]["pipeline"]
            self.assertGreater(after["history_clears"], before["history_clears"],
                               "%s: a real change cleared no history: %s"
                               % (name, after["resets"]))
            if drops_caches:
                self.assertGreater(after["resets"].get("scene revision", 0),
                                   before["resets"].get("scene revision", 0),
                                   "%s: a real change reset nothing: %s"
                                   % (name, after["resets"]))
                self.assertGreater(after["cache_drops"], before["cache_drops"],
                                   "%s: a content change kept every cache" % name)
            else:
                self.assertGreater(after["resets"].get("camera revision", 0),
                                   before["resets"].get("camera revision", 0),
                                   "%s: an orbit cleared nothing at all: %s"
                                   % (name, after["resets"]))
                self.assertNotIn("scene revision", after["resets"],
                                 "%s: an orbit was billed as a scene change: %s"
                                 % (name, after["resets"]))
                self.assertEqual(before["cache_drops"], after["cache_drops"],
                                 "%s: an orbit dropped a cache the camera cannot invalidate"
                                 % name)
                self.assertEqual({"reasons": "camera revision", "caches": ""},
                                 after["last_reset"],
                                 "%s: the report cannot tell the two actions apart" % name)
            self.assertLess(after["history_frames"], arp_pipeline.ARP_CONVERGENCE_FRAMES,
                            "%s: the history kept %d samples across a change"
                            % (name, after["history_frames"]))
            self.assertGreater(renderer.convergence_frames_needed(), 0,
                               "%s: nothing asks the viewport to refill the history" % name)
            pixels = offscreen.render_to_array(renderer)
            back = renderer.stats()["arp"]["pipeline"]
            self.assertEqual(arp_pipeline.ARP_CONVERGENCE_FRAMES, back["history_frames"],
                             "%s: the picture never re-converged after the reset" % name)
            self.assertEqual([HEIGHT, WIDTH, 4], list(pixels.shape))

    def test_disable_enable_dispose_leaves_no_arp_objects_and_survives_a_second_call(self):
        """SPEC 6.2's teardown duty, counted rather than trusted.

        The order a viewport can produce: armed, converged, switched off, switched
        back on, disposed. ``_dispose_arp`` releases the object that owns the targets
        and clears the renderer's handle, and a re-enable has to find the seam able to
        run again rather than holding a dead pipeline. The allocator counts both
        directions of every allocation it makes, so "nothing left behind" is a number:
        textures created equals textures released, views created equals views
        released, no set resident and no live set at all. ``dispose`` is documented as
        terminal, has to be safe to call twice, and has to leave ``render`` refusing
        with a sentence that names the disposal instead of a validation error about a
        destroyed device object.
        """
        renderer, _px = self.arp_frame(**{"ground.enable": True})
        pipeline = renderer._arp
        pool = pipeline.target_pool
        frames = renderer.stats()["arp"]["frames"]
        self.assertGreater(int(pool.stats()["texture_creates"]), 0)
        renderer.set_arp_enabled(False)
        self.assertFalse(renderer.stats()["arp"]["active"])
        renderer.set_arp_enabled(True)
        offscreen.render_to_array(renderer)
        self.assertIs(pipeline, renderer._arp,
                      "a re-enable built a second pipeline instead of reusing the session's")
        self.assertGreater(renderer.stats()["arp"]["frames"], frames,
                           "the re-enabled branch drew no frames")
        live = pool.live_targets()
        self.assertIsNotNone(live)
        outstanding = int(live and len(live.textures()))
        stats = pool.stats()
        self.assertEqual(stats["texture_creates"] - stats["texture_releases"], outstanding,
                         "the live set is not the difference between creates and releases")
        renderer.dispose()
        self.assertIsNone(renderer._arp, "dispose kept the pipeline alive")
        self.assertEqual({}, renderer._arp_modules)
        self.assertIsNone(renderer._arp_source_cache)
        self.assertTrue(pipeline.disposed)
        self.assertIsNone(pipeline.stage("gtao"), "a disposed pipeline still holds its stages")
        after = pool.stats()
        self.assertEqual(0, after["resident"], "a disposed pool still holds a target set")
        self.assertIsNone(pool.live_targets())
        self.assertEqual(after["texture_creates"], after["texture_releases"],
                         "%d ARP textures were never released"
                         % (after["texture_creates"] - after["texture_releases"]))
        self.assertEqual(after["view_creates"], after["view_releases"],
                         "%d ARP views were never released"
                         % (after["view_creates"] - after["view_releases"]))
        self.assertTrue(after["disposed"])
        renderer.dispose()
        with self.assertRaises(RuntimeError) as caught:
            renderer.render()
        self.assertIn("disposed", str(caught.exception).lower(), str(caught.exception))

    # -- the reporting lane -----------------------------------------------

    def test_the_shadow_group_is_reported_live_and_darkens_the_frame(self):
        """A registered shadow pass has to answer for its own pixels.

        The stage landed after this case was written, and what it replaced was the
        opposite claim: all seven shadow controls were inert because nothing painted a
        map, and the case that said so was a conjunction of "nothing changed" and "the
        report says there is no pass". Only the second half survives. ``shadow.enable``
        false takes the slot out of the route and leaves its own ``last_reason`` behind,
        and true hands the shading pass a block -- which is now a claim about the
        picture as well, because a shadow term is a multiplier no greater than one on a
        surface the light reaches, so an armed frame can only ever be the darker of the
        two. Nothing may get brighter: a texel that gains luma when a shadow is switched
        on is a comparison running the wrong way, which is why the assertion is written
        as an empty set rather than as a tolerance around the mean.

        The scene is the one that makes the law testable rather than merely visible. The
        shipped fixture lights the cube from above, where its own shadow hides under it,
        so the arm lowers the light to a raking angle and keeps the analytic plane as the
        only receiver large enough to hold a shadow beside the caster. ``taa.enable`` is
        off so the two arms differ by the shadow term and by nothing else: with the
        temporal lane gone the SMAA pair is deterministic, and a one-luma difference
        between two frames of one session would otherwise be a jitter phase rather than
        a shadow.

        The azimuth is part of the fixture, not a detail. A raking sun has to put the
        streak on the side of the cube the camera can see: the eye sits at roughly
        (2.13, 1.48, 2.04), so a light with ``+z`` in it throws the ground shadow behind
        the caster, where the cube's own silhouette covers it, and the frame then answers
        0 changed texels for a pipeline that is doing everything right. That arm measured
        0 for ``shadow.enable`` and for all six knobs after the volume fit landed, which is
        how it was found. The direction of the shadow -- the caster's centre pushed back
        along the light ray onto the receiver, through the camera the scene was fitted with
        -- is pinned where the stage is owned, in ``ShadowFrameTest``'s
        ``test_01_the_caster_darkens_the_receiver_where_the_light_puts_it``, and is not
        re-derived here.
        """
        arms = {"ground.enable": True, "taa.enable": False,
                "light.dir": (0.8, 0.3, -0.5), "smaa.threshold": 1.0}
        # The blend is inerted for this pair: with the spatial path live, a texel whose
        # neighbours the shadow darkened can come out of the tone pass brighter than it
        # went in (the corner blend's own reach, proven one texel of 7 883 by two codes
        # in the occlusion case above on this very fixture).  The receiver claim --
        # nothing gets brighter when the shadow switches on -- holds where the blend
        # cannot move a texel, so the pair runs with the threshold at its ceiling and
        # the tone pass is a point operation on the composite's own output.
        off_renderer, lit = self.arp_frame(**dict(arms, **{"shadow.enable": False}))
        on_renderer, shaded = self.arp_frame(**arms)
        brighter = int((self.luma(shaded) > self.luma(lit) + 1).sum())
        moved = self.changed_texels(lit, shaded)
        self.assertEqual(0, brighter,
                         "switching the shadow on made %d texels brighter by more than one "
                         "luma, so the receiver test runs the wrong way (the same pair moves "
                         "%d texels in total)" % (brighter, moved))
        self.assertGreater(moved, 0,
                           "shadow.enable changes 0 of %d texels while the report says the "
                           "pass encoded %s times, so the panel is offering a shadow group "
                           "that paints nothing" % (shaded.size // 4,
                                                    self.passes(on_renderer)["shadow"]))
        self.assertLess(float(self.luma(shaded).mean()), float(self.luma(lit).mean()),
                        "the armed frame is no darker than the shadowless one: %.4f against "
                        "%.4f" % (float(self.luma(shaded).mean()),
                                  float(self.luma(lit).mean())))
        armed = self.passes(on_renderer)["shadow"]
        for key in ("registered", "in_route", "encoded"):
            self.assertTrue(armed[key], "%s in %s" % (key, armed))
        self.assertEqual(0, armed["failures"], armed)
        skipped = self.passes(off_renderer)["shadow"]
        self.assertFalse(skipped["in_route"], "a disabled shadow is still in the route")
        self.assertFalse(skipped["encoded"], "a disabled shadow encoded work")
        self.assertIn("shadow.enable", skipped["last_reason"], skipped["last_reason"])

    def test_the_shadow_controls_are_ordered_by_the_filter_they_name(self):
        """Each knob belongs to a filter that is in the route, so each has to show.

        ``shadow.bias`` is the group's own depth-first law and the one worth spelling:
        a receiver pushed further along the light ray against a painted map is
        progressively less occluded, so the frame mean has to travel toward the
        shadowless arm as the bias grows, and the extremes must not be the same picture.
        ``shadow.resolution`` is the second one with a stated mechanism rather than a
        hope, and the mechanism is the taps and not the bias: the two depth lanes are packed
        as a number of MAP TEXELS of the volume, so a coarser map buys the same compare with
        a longer world push, while every tap of ``arp_shadow_disk_tap`` is counted in texels
        and ``arp_shadow_pcss`` converts its penumbra width by the texel lane. Half the map
        therefore blurs the same kernel over twice the ground and moves the boundary by the
        texel the compare is counted in -- which is a picture difference with no bias drift in
        it. ``shadow.samples`` and
        ``shadow.radius`` belong to the PCF kernel the default mode runs, ``shadow.mode``
        ``vsm`` is a different filter over the same map, and ``shadow.extent`` rescales the
        fitted volume, so a texel of map covers a different distance -- each a claim about
        the picture rather than about a branch.

        FINDING, since resolved twice. This case was red at the shipped defaults for two
        unrelated reasons, both in the stage rather than in the arm. The volume was framed
        as ``shadow.extent`` times the caster radius around the scene centre, so a 17
        degree sun moved a 1.4-unit cube's ground shadow about 4.4 world units away and
        the whole streak fell outside the map; ``shadow_fit`` now frames the casters plus
        the point where the top edge lands on the floor, capped by ``SHADOW_FIT_REACH_CAP``
        scene radii and by the plane's own extent. And the bias knob was packed as a raw
        world number while documented as a fraction of a scene radius, so the shipped 0.04
        read as 0.04 world units on a cube-sized scene -- enough to erase what little
        shadow the framing had kept. Sizing it by the caster feature next made one knob
        value a different depth on every asset and framing -- 3.65 map texels on tier D,
        68.3 at a 640x360 window, and pinned to the one-texel floor on tier A, where 0.0,
        0.01 and 0.04 drew byte-identical frames -- so the two depth lanes are counted in
        map texels now, which makes the shipped default the same 1.28-texel compare on
        every tier, and only ``shadow.normal_bias`` keeps a scene unit: the caster feature,
        measured separately from the fitted volume so that a long shadow does not buy a
        long offset and a larger map does not move where a shadow falls.
        What the arm above measures, re-run after that re-sizing: 1188 / 3290 / 660 / 1162
        / 6683 / 2133 texels for resolution, vsm, samples, radius, normal_bias and extent,
        and frame means 106.5587 / 106.5588 / 106.5838 for bias 0.0, 0.04 and 0.5 -- the
        first two sit one ten-thousandth apart because 0.0 is floor-bound at one texel and
        0.04 only buys 1.28, which is the pair the mean can barely separate; the sibling
        case above moves 18160 texels with none brighter for ``shadow.enable``.
        """
        arms = {"ground.enable": True, "taa.enable": False,
                "light.dir": (0.8, 0.3, -0.5)}
        _r, shaded = self.arp_frame(**arms)
        for key, value in (("shadow.resolution", 512), ("shadow.mode", "vsm"),
                           ("shadow.samples", 32), ("shadow.radius", 0.0),
                           ("shadow.normal_bias", 0.0), ("shadow.extent", 3.0)):
            _a, px = self.arp_frame(**dict(arms, **{key: value}))
            self.assertGreater(self.changed_texels(shaded, px), 0,
                               "shadow.%s=%r changed 0 texels of a frame whose shadow pass "
                               "reports %s, so the control reaches no filter"
                               % (key.split(".")[-1], value, self.passes(_a)["shadow"]))
        means = []
        for bias in (0.0, 0.04, 0.5):
            _b, px = self.arp_frame(**dict(arms, **{"shadow.bias": bias}))
            means.append(round(float(self.luma(px).mean()), 4))
        self.assertTrue(all(later > earlier for earlier, later in zip(means, means[1:])),
                        "a longer depth bias did not monotonically lift the shadow off the "
                        "receiver: %s" % means)

    def test_the_two_documented_no_ops_are_named_in_the_report(self):
        """README's "the two deliberate no-ops are named", checked as a report contract.

        ``taa.enable`` false hands the temporal pass to SMAA, and with no AO term left
        the composite is skipped outright rather than run to a neutral value -- the two
        cases ``README.md`` lists as intentional rather than as bugs. Both have to be
        legible without reading a shader: the route carries the first, and the second
        carries the route membership plus a ``last_reason`` that names the condition
        that was missing. The route is also asserted to be the slot order it is built
        from, because a route that reordered while it was being described would make
        every membership claim above it meaningless.

        The shadow slot is in the exact list because it does not depend on the AO lanes:
        with every occlusion term off the frame still has a map to paint, so the route
        keeps ``shadow`` and drops ``hiz`` -- the pyramid is built only for the passes
        that march it, which is the same reasoning that drops the composite.
        """
        no_ao, _px = self.arp_frame(**{"gtao.enable": False, "dfao.enable": False,
                                      "contact.enable": False})
        route = no_ao.stats()["arp"]["pipeline"]["route"]
        self.assertEqual(["shadow", "visibility", "shading", "taa", "tonemap"], route,
                         "with every AO term off the route is %s" % route)
        composite = no_ao.stats()["arp"]["pipeline"]["passes"]["composite"]
        self.assertFalse(composite["in_route"], "the composite ran with no AO term to apply")
        self.assertFalse(composite["encoded"])
        self.assertIn("AO", composite["last_reason"], composite["last_reason"])
        self.assertEqual(0, composite["failures"])
        with_ao, _px = self.arp_frame(**{"gtao.enable": True, "dfao.enable": True,
                                        "contact.enable": True, "ground.enable": True})
        armed_route = with_ao.stats()["arp"]["pipeline"]["route"]
        self.assertIn("composite", armed_route)
        self.assertEqual([slot for slot in arp_pipeline.PASS_SLOTS if slot in armed_route],
                         armed_route, "the route is not the slot order it is built from: %s"
                         % armed_route)

    def test_a_shipped_switch_that_arp_does_not_honour_is_named_in_the_report(self):
        """``fidelity_notes()["arp"]`` is documented as the lane for exactly this.

        The lane's stated job -- README's table -- is "which shipped switches lost
        their effect on this frame, and why", and it does carry that sentence for the
        channel table, the debug overlay layers, the selection highlight and the voxel
        path. ``set_background_enabled`` is a shipped switch of the same kind, and its
        own docstring is explicit about what it is for: turning the gradient pass off
        leaves the discarded fragments at a transparent clear "so a canvas that
        composites over a widget background still gets the colour it asked for".

        The requirement has two halves and the fix has two halves to match, one per
        group of assertions below: ``arp_post.wgsl`` takes the tone pass's alpha from the
        frame context's clear colour rather than from a literal, so an ARP frame asked for
        a transparent clear answers 0 at the texels it paints, and
        ``Renderer._arp_frame_notes_for`` opens the lane with how ARP covers for the
        absent pass -- the gradient is not in the pass list, and the note says the tone
        pass draws it and that an empty texel keeps the clear value when the switch is
        off. Measured on converged 480x300 frames from fresh sessions with the plane on,
        off against on moves 63273 texels: 47369 of them are the ones ARP hit nothing on,
        and those now move in the colour bytes as well, because that is where the ramp
        goes; the other 15904 are the texels along the silhouettes, which move in the
        alpha byte alone. Counting any-byte differences is the form that survives both
        halves. The transparency also has to follow the geometry rather than flood the
        window, and it does -- 80727 texels stay opaque and 63273 answer zero on the
        plane arm, and switching the plane off moves 51440 of those back to transparent,
        which is the third assertion. A caller compositing the canvas over a widget is the
        party the alpha is for, so a change no RGB comparison could see is still the
        change this switch exists to make.
        """
        _on, with_background = self.arp_frame(**{"ground.enable": True})
        off_renderer, without = self.arp_frame(background=False, **{"ground.enable": True})
        inert = self.changed_texels(with_background, without)
        _s, shipped_on = self.shipped_frame(background=True)
        _t, shipped_off = self.shipped_frame(background=False)
        shipped_moves = self.changed_texels(shipped_on, shipped_off)
        self.assertNotEqual(0, inert,
                            "set_background_enabled(False) changed %d of %d texels of an ARP "
                            "frame (the same switch moves %d texels of the shipped frame) and "
                            "the arp note lane carries %d notes, none of them the background: "
                            "%s; the frame's minimum alpha is %d, so a canvas composites "
                            "opaque black over the widget the switch was meant to reveal"
                            % (inert, without.size // 4, shipped_moves,
                               len(off_renderer.fidelity_notes()["arp"] or []),
                               off_renderer.fidelity_notes()["arp"],
                               int(without[:, :, 3].min())))
        lane = " ".join(off_renderer.fidelity_notes()["arp"] or []).lower()
        self.assertIn("background", lane, off_renderer.fidelity_notes()["arp"])
        self.assertEqual(255, int(with_background[:, :, 3].min()),
                         "an ARP frame that asked for a background is not opaque everywhere")
        self.assertEqual(0, int(without[:, :, 3].min()),
                         "the transparent clear never reaches the frame's alpha byte")
        # Transparency that does not track coverage is a different bug wearing the same
        # number: a frame that went fully transparent would pass the two assertions above.
        _g, plane_off = self.arp_frame(background=False, **{"ground.enable": False})
        covered = int((without[:, :, 3] == 255).sum())
        bare = int((plane_off[:, :, 3] == 255).sum())
        self.assertGreater(covered, bare,
                           "the opaque texels of an ARP frame did not shrink when the ground "
                           "plane left the scene: %d with it, %d without, so the alpha is not "
                           "the coverage the tone pass writes" % (covered, bare))
        self.assertGreater(covered - bare, 10000,
                           "removing a plane that fills most of the view only turned %d texels "
                           "transparent" % (covered - bare))
