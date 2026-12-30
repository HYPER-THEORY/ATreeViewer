"""The string rules of CONTRACT.md 10.113, as machine assertions (owner: dev6).

Run it directly, no pytest needed::

    py -3.11 -m unittest tests.test_arp_strings

``atreeviewer/ui/arp_strings.py`` is where the Advanced Render panel's three string-level
defects are given a home, and this file is what makes each of them a rule rather than a
preference.  Five classes, one per promise the module makes:

``TipCeilingTest``
    The ceiling and the shape of a cut line: single-spaced, whole words, exactly three dots,
    no stranded comma, and stable under a second pass.  ``tip`` is called on every shipped
    description in ``params.py``, so the number is proved against the text that made the rule
    necessary rather than against a typed-in sample.
``OneLineTest``
    :func:`arp_strings.one_line` on the values a call actually produces -- ``None``, an ``int``,
    a list, a string with a non-ASCII byte -- where the ceiling has to hold after the escaping
    has already made the line longer.
``ComposeTipTest``
    The discard order.  A gate reason is the answer to the question being asked, so the blurb is
    what pays for the ceiling, and it pays whole: a blurb is either carried complete or dropped
    outright, and the reason is only cut when nothing else is left to drop.  Asserted on the pair
    that overflows, and on every pair the shipped table can reach.
``DisplayTokenTest``
    The display/value split.  The table's caps, the pass-through for a token nobody declared, the
    untouched ``int`` from a count row, and the two directions of the claim that this is display
    only: ``params.format_value`` still answers in lower case, and a display text handed back to
    ``params`` still lands on the token it came from.
``TokenVocabularyTest``
    The table-driven case 10.113 asks for.  ``display_token`` may rename a word ``params`` knows
    and must leave alone a word it would refuse, so the table's domain is pinned against the
    grammar rather than against this file's opinion of it.
``ModuleHygieneTest``
    Contract section 7 and the ASCII rule, read off the source: no module-scope ``render`` import,
    every byte under 0x80.  Both are cheap and both are the kind of thing a later edit undoes by
    accident while adding an import that looks harmless.

The module imports ``params`` the way the panel does -- on call, not at module scope -- because
this suite runs on a tree whose render layer may be mid merge, and a string helper that cannot be
imported is a string helper no panel can use.
"""

from __future__ import annotations

import ast
import os
import re
import sys
import unittest
from itertools import product

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(HERE)
for entry in (ROOT, HERE):
    if entry not in sys.path:
        sys.path.insert(0, entry)

from atreeviewer.ui import arp_strings  # noqa: E402

MODULE_PATH = os.path.join(ROOT, "atreeviewer", "ui", "arp_strings.py")


def _arp_params():
    from atreeviewer.render.advrender import params as module
    return module


#: A description long enough to need the cut, built rather than quoted so the number this
#: file asserts cannot be satisfied by a string that happens to already be short.
_LONG = (
    "pcf is a fixed kernel, pcss searches for blockers and grows the kernel with the "
    "distance between the receiver and the blocker, and vsm blurs a depth histogram so a "
    "wide light can be soft without a walk over the map at all."
)


class TipCeilingTest(unittest.TestCase):
    """The 80 character ceiling and the shape of what a cut leaves behind."""

    def test_the_ceiling_is_eighty(self):
        self.assertEqual(arp_strings.TIP_LIMIT, 80)
        self.assertEqual(arp_strings.ELLIPSIS, "...")
        self.assertTrue(arp_strings.ELLIPSIS.isascii())

    def test_short_text_is_returned_verbatim(self):
        # No cut, no marker: an ellipsis on a line that lost nothing is a claim about text
        # that is not there.
        self.assertEqual(arp_strings.tip("a short sentence"), "a short sentence")
        self.assertEqual(arp_strings.tip(""), "")

    def test_internal_whitespace_is_folded_and_ends_are_stripped(self):
        messy = "  the\n\tpanel reads   this\r\n as one line   "
        folded = arp_strings.tip(messy)
        self.assertEqual(folded, "the panel reads this as one line")
        self.assertNotIn("\n", folded)
        self.assertNotIn("  ", folded)

    def test_a_long_line_is_cut_at_the_last_whole_word_that_fits(self):
        cut = arp_strings.tip(_LONG)
        self.assertLessEqual(len(cut), arp_strings.TIP_LIMIT)
        self.assertTrue(cut.endswith(arp_strings.ELLIPSIS), cut)
        body = cut[:-len(arp_strings.ELLIPSIS)]
        # The body is a prefix of the folded, case-washed original and stops on a word: the
        # character the cut spent is a space, so no letter was taken from the middle of a word.
        # The wash is part of the baseline because it runs first -- an abbreviation is four or five
        # characters either way, so capitalising moves no word across the boundary.
        folded = " ".join(_LONG.split())
        washed = arp_strings.display_sentence(folded)
        self.assertTrue(washed.startswith(body), body)
        remainder = washed[len(body):]
        self.assertTrue(remainder.startswith(" "), repr(remainder[:1]))
        self.assertNotEqual(body[-1:], " ")

    def test_the_marker_is_exactly_three_dots_and_not_four(self):
        # A sentence that ended on a full stop at the cut point would otherwise read
        # "gamma....", which claims two endings for one sentence.
        cut = arp_strings.tip("alpha beta gamma. delta epsilon zeta eta theta iota kappa", 25)
        self.assertEqual(cut, "alpha beta gamma...")
        self.assertTrue(cut.endswith("..."), cut)
        self.assertFalse(cut.endswith("...."), cut)
        self.assertEqual(cut.count("..."), 1, cut)

    def test_a_cut_never_leaves_a_dangling_comma(self):
        text = ("the kernel is fixed, so a wide light stays hard, and the only way to see "
                "the difference is to move the radius row")
        for limit in range(1, 60):
            cut = arp_strings.tip(text, limit)
            self.assertLessEqual(len(cut), limit, "limit %d gave %r" % (limit, cut))
            body = cut[:-len(arp_strings.ELLIPSIS)] if cut.endswith("...") else cut
            self.assertFalse(body.endswith((" ", ",", ";", ":")), "limit %d left %r" % (limit, cut))

    def test_tip_is_idempotent(self):
        # The panel recomputes every mark on every write, so a tooltip that erodes one word
        # per recomputation is a tooltip that disappears while a slider is being dragged.
        cases = [_LONG, "a, b, c, " * 30, "one", "", "x" * 200, "  spaced   out  "]
        for text in cases:
            once = arp_strings.tip(text)
            self.assertEqual(arp_strings.tip(once), once, repr(text[:40]))

    def test_every_shipped_description_fits_the_ceiling_once_cut(self):
        params = _arp_params()
        for name in params.ARP_PARAM_NAMES:
            description = params.spec(name).description or ""
            if not description:
                continue
            cut = arp_strings.tip(description)
            self.assertLessEqual(
                len(cut), arp_strings.TIP_LIMIT,
                "%s: tooltip of %d chars from a %d char description"
                % (name, len(cut), len(description)))
            self.assertEqual(arp_strings.tip(cut), cut, "%s: not idempotent" % name)
            self.assertFalse(cut[:-3].endswith(",") if cut.endswith("...") else False,
                             "%s: dangling comma %r" % (name, cut))

    def test_the_description_lanes_are_untouched_by_the_ceiling(self):
        # The rule bounds what the panel prints, not what the table stores: vis.cells keeps its
        # whole paragraph because README and the CLI still quote it.
        params = _arp_params()
        longest = max(params.ARP_PARAM_NAMES,
                      key=lambda n: len(params.spec(n).description or ""))
        self.assertEqual(longest, "vis.cells")
        self.assertEqual(len(params.spec(longest).description), 2817)
        self.assertEqual(
            sum(1 for n in params.ARP_PARAM_NAMES
                if len(params.spec(n).description or "") > arp_strings.TIP_LIMIT),
            47, "the measurement 10.113 cites is the one the rule was written against")

    def test_an_abbreviation_in_prose_reaches_the_screen_in_caps(self):
        """Defect 9, pinned at the door: a tooltip never prints ``vsm`` or ``pcss``.

        The complaint was two gate sentences -- "Works only when Filter is set to pcss" and its
        ``vsm`` twin -- because ``params.gate_reason`` writes the stored token and the panel copied
        the sentence straight through.  The wash lives in this module rather than at the join site
        for the reason the docstrings above give: a tooltip is assembled by :func:`tip` and
        :func:`compose_tip` from both sides, and the tests derive their expectations from these two
        functions.  Every abbreviation :data:`DISPLAY_TOKENS` spells in capitals has to survive here
        in capitals; ``Reinhard``, ``Filmic`` and ``None`` are deliberately absent, because prose
        uses those mid clause and the writer's case is the one that stays.
        """
        cases = {
            "Works only when Filter is set to pcss":
                "Works only when Filter is set to PCSS",
            "Works only when Filter is set to vsm":
                "Works only when Filter is set to VSM",
            "Ignored by pcf and vsm.": "Ignored by PCF and VSM.",
            "the taa row averages what gtao and dfao left": 
                "the TAA row averages what GTAO and DFAO left",
            "smaa covers the edge": "SMAA covers the edge",
            "aces is the fitted curve": "ACES is the fitted curve",
        }
        for raw, shown in cases.items():
            self.assertEqual(arp_strings.tip(raw), shown, raw)
            self.assertEqual(arp_strings.compose_tip(raw, ""), shown, raw)
            self.assertEqual(arp_strings.one_line(raw), shown, raw)

    def test_the_wash_touches_whole_words_and_nothing_else(self):
        """The word rule, stated so a later edit cannot widen it by accident.

        A lower-case word run equal to an abbreviation key is replaced; anything else comes back as
        it arrived.  That is what keeps ``vsm_blur`` -- a key a sentence may name -- out of the wash
        while ``vsm`` alone goes through, and what keeps an already-capitalised heading, a name like
        ``Tavsm``, and the ordinary words ``none``/``reinhard``/``filmic`` used in prose intact.
        """
        self.assertEqual(arp_strings.tip("a value in shadow.vsm_blur or PCF or Tavsm"),
                         "a value in shadow.vsm_blur or PCF or Tavsm")
        self.assertEqual(arp_strings.tip("a vsm and a PCF and a Tavsm"),
                         "a VSM and a PCF and a Tavsm")
        self.assertEqual(arp_strings.tip("none of them is on; reinhard stays soft"),
                         "none of them is on; reinhard stays soft")
        # Idempotence again: the panel recomputes every mark on every write.
        for text in ("Filter is set to pcss", "shadow.vsm_blur is read by vsm"):
            once = arp_strings.tip(text)
            self.assertEqual(arp_strings.tip(once), once, text)

    def test_every_gate_sentence_the_table_can_write_shows_its_caps(self):
        """The shipped table, not a typed-in pair: no reachable gate sentence prints lower case.

        Walked over the switches and mode choices the panel can actually be in, so the day a gate
        names a new token the sentence it writes is covered here without anyone adding a case.  The
        raw sentence is asserted to keep the stored spelling too -- the accessible description and
        ``arpInert`` carry it verbatim, and 10.3 says a reason stays what the table said.
        """
        params = _arp_params()
        # ``enable`` and ``shadow.enable`` are gates themselves, so they ride along as fixed facts
        # rather than as axes of the walk: with the master down every row is gated by it and no mode
        # sentence is ever what the panel reaches.
        switches = ("contact.enable", "dfao.enable", "ground.enable",
                    "gtao.enable", "taa.enable")
        modes = tuple(params.spec("shadow.mode").choices)
        abbrevs = tuple(arp_strings.ABBREVIATIONS)
        lowered = []
        mentions = 0
        for flags in product((True, False), repeat=len(switches)):
            state = dict(zip(switches, flags))
            state[params.MASTER_KEY] = True
            state["shadow.enable"] = True
            for mode in modes:
                state["shadow.mode"] = mode
                for name in params.ARP_PARAM_NAMES:
                    raw = params.gate_reason(name, state)
                    if not raw:
                        continue
                    shown = arp_strings.tip(raw)
                    if any(token.upper() in shown for token in abbrevs):
                        mentions += 1
                    bad = [token for token in abbrevs
                           if re.search(r"(?<![A-Za-z0-9_])%s(?![A-Za-z0-9_])" % token, shown)]
                    if bad:
                        lowered.append((raw, shown, bad))
                    # The table's own record is untouched by the display lane.
                    self.assertTrue(shown.lower().startswith(raw.lower()) or raw.lower() in
                                    shown.lower(), raw)
        self.assertGreaterEqual(mentions, 12,
                                "the walk reached %d abbreviation sentences; it should reach every "
                                "gate that names a mode" % mentions)
        self.assertEqual(lowered, [],
                         "gate sentences that still print a lower-case abbreviation: %r"
                         % (lowered[:6],))

    def test_a_custom_limit_is_honoured(self):
        cut = arp_strings.tip(_LONG, 40)
        self.assertLessEqual(len(cut), 40)
        self.assertTrue(cut.endswith("..."))
        self.assertEqual(arp_strings.tip("exactly forty characters long text", 40),
                         "exactly forty characters long text")

    def test_an_impossibly_small_limit_still_respects_the_ceiling(self):
        # A limit under the marker is a caller bug, and the ceiling is what wins: the marker is
        # shortened rather than the line being allowed past the bound.
        for limit in (0, 1, 2):
            cut = arp_strings.tip(_LONG, limit)
            self.assertLessEqual(len(cut), limit, "limit %d gave %r" % (limit, cut))


class OneLineTest(unittest.TestCase):
    """:func:`one_line` on the shapes a call actually returns."""

    def test_a_string_is_folded_the_same_way(self):
        self.assertEqual(arp_strings.one_line("two\n  words"), "two words")

    def test_non_text_values_arrive_as_their_single_line_form(self):
        self.assertEqual(arp_strings.one_line(None), "")
        self.assertEqual(arp_strings.one_line(512), "512")
        self.assertEqual(arp_strings.one_line(True), "True")
        self.assertEqual(arp_strings.one_line([1, 2]), "[1, 2]")

    def test_a_non_ascii_value_leaves_as_a_name_not_a_byte(self):
        # tools/check_ascii.py's rule is a repository rule; this is the same rule at run time, so
        # a table entry that grows a typographic character cannot put it on screen.
        line = arp_strings.one_line(u"soft \u00e9 clamp")
        self.assertTrue(line.isascii(), repr(line))
        self.assertIn("\\xe9", line)
        self.assertLessEqual(len(line), arp_strings.TIP_LIMIT)

    def test_the_ceiling_holds_after_escaping_lengthened_the_line(self):
        # Escaping runs before the cut on purpose: a \uXXXX name cut in half is a character
        # nobody wrote, and the bound has to be measured against the text that is printed.
        line = arp_strings.one_line(u"\u00e9 " * 60)
        self.assertTrue(line.isascii())
        self.assertLessEqual(len(line), arp_strings.TIP_LIMIT)
        self.assertEqual(arp_strings.one_line(line), line)

    def test_a_long_line_is_cut_on_a_word_too(self):
        line = arp_strings.one_line("alpha beta gamma delta " * 10)
        self.assertTrue(line.endswith("..."))
        self.assertNotIn("  ", line)


class ComposeTipTest(unittest.TestCase):
    """The join, the ceiling on the whole, and the order things are discarded in."""

    def test_two_short_halves_are_joined_by_two_dashes(self):
        self.assertEqual(arp_strings.compose_tip("shadow.enable is off", "the map's own words"),
                         "shadow.enable is off -- the map's own words")

    def test_an_empty_blurb_leaves_the_reason_alone_without_a_separator(self):
        # A float row puts its sentence on the slider and nothing on the field, so the empty
        # half is the common case rather than a corner: a dangling " -- " is a promise of text.
        self.assertEqual(arp_strings.compose_tip("gated by shadow.enable", ""),
                         "gated by shadow.enable")
        self.assertFalse(arp_strings.compose_tip("r", "").endswith("--"))
        self.assertEqual(arp_strings.compose_tip("", "just the blurb"), "just the blurb")
        self.assertEqual(arp_strings.compose_tip("", ""), "")

    def test_the_whole_string_is_bounded_not_each_half(self):
        out = arp_strings.compose_tip("a" * 40, "b" * 40)
        self.assertLessEqual(len(out), arp_strings.TIP_LIMIT, "%d chars" % len(out))
        # Both halves individually fit and the pair does not: the ceiling is on the joined line.
        self.assertLessEqual(len("a" * 40), arp_strings.TIP_LIMIT)
        self.assertLessEqual(len("b" * 40), arp_strings.TIP_LIMIT)

    def test_the_reason_stays_intact_when_the_blurb_is_what_overflows(self):
        # The discard order, in the shape the panel hits it: a gate sentence is the answer, a
        # description is the gloss, and the gloss is what pays for the ceiling.  It pays with the
        # whole of itself rather than a part, because a cut tail is a sentence the table never
        # wrote -- the clipping the row description lane exists to remove.  The table-driven case
        # below is the one where both halves individually fit and only the join is too long.
        reason = "this row waits on shadow.enable"
        blurb = ("pcf is a fixed kernel, pcss searches for blockers and grows the kernel with "
                 "the distance between receiver and blocker, and vsm blurs a depth histogram "
                 "so a wide light can stay soft")
        self.assertLessEqual(len(reason), arp_strings.TIP_LIMIT)
        self.assertGreater(len(reason + arp_strings.TIP_JOIN + blurb), arp_strings.TIP_LIMIT)
        out = arp_strings.compose_tip(reason, blurb)
        self.assertEqual(out, reason)
        self.assertIn("shadow.enable", out)
        self.assertLessEqual(len(out), arp_strings.TIP_LIMIT)
        self.assertNotIn(arp_strings.TIP_JOIN, out, out)
        self.assertNotIn(arp_strings.ELLIPSIS, out, out)

    def test_the_blurb_is_dropped_before_the_reason_loses_a_word(self):
        # A reason with only a hair of room left cannot carry a whole word of blurb, and the
        # answer is the reason alone -- not a reason with a stub and not a shorter reason.  The
        # expected form is the shown one: the join washes both halves through the same door the
        # ceiling uses, so an abbreviation reads in caps here as it does in a choice cell.
        reason = "waiting on taa.enable and the resolve"
        out = arp_strings.compose_tip(reason, "x")
        self.assertLessEqual(len(out), arp_strings.TIP_LIMIT)
        self.assertTrue(out.startswith(arp_strings.tip(reason)) or out == reason, out)
        # And a reason that fills the line on its own keeps every word it has.
        long_reason = "gate " * 15
        quiet = arp_strings.compose_tip(long_reason, "blurb blurb blurb")
        self.assertEqual(quiet, arp_strings.tip(long_reason))
        self.assertNotIn("blurb", quiet)

    def test_a_reason_longer_than_the_ceiling_is_cut_only_when_nothing_is_left_to_drop(self):
        reason = _LONG
        out = arp_strings.compose_tip(reason, "and the short gloss")
        self.assertLessEqual(len(out), arp_strings.TIP_LIMIT)
        self.assertNotIn("short gloss", out)
        self.assertTrue(out.endswith("..."))

    def test_the_composition_survives_a_second_pass(self):
        out = arp_strings.compose_tip("gated by shadow.enable", _LONG)
        self.assertEqual(arp_strings.tip(out), out)

    def test_the_separator_is_the_one_the_panel_has_always_used(self):
        self.assertEqual(arp_strings.TIP_JOIN, " -- ")
        self.assertTrue(arp_strings.TIP_JOIN.isascii())

    def test_no_reachable_composite_breaches_the_ceiling(self):
        """The composite that overflows even though both of its halves fit.

        Every gate sentence the shipped table can produce -- taken at the widest it ever gets
        across the switch and mode combinations the panel can actually be in -- joined to the hint
        the same row shows once it is live.  Both halves individually sit inside the ceiling and
        the join does not: the built panel handed its widgets 94 tooltips over 80, the longest 126
        and 137 somewhere across the reachable states, and not one of them was a long hint or a
        long sentence.  Asserted against the table rather than a typed-in pair, because the pair
        that broke the ceiling was the ordinary case and not an edge.
        """
        module = _arp_params()
        keys = list(module.ARP_PARAM_NAMES)
        bools = [n for n in keys if module.spec(n).kind == module.BOOL]
        modes = [n for n in keys if module.spec(n).kind in (module.MODE, module.COUNT)]
        widest = {}  # type: dict
        for index in range(2 ** len(bools)):
            state = dict((n, module.default(n)) for n in keys)
            for bit, key in enumerate(bools):
                state[key] = bool(index >> bit & 1)
            for shift, key in enumerate(modes):
                choices = module.spec(key).choices
                state[key] = choices[(index >> shift) % len(choices)]
            for name in keys:
                text = arp_strings.one_line(module.gate_reason(name, state) or "")
                if len(text) > len(widest.get(name, "")):
                    widest[name] = text
        checked = 0
        for name in sorted(widest):
            reason = widest[name]
            if not reason:
                continue
            blurb = arp_strings.one_line(module.hint(name))
            # Both halves are legal on their own.  That is the whole point of the case.
            self.assertLessEqual(len(reason), arp_strings.TIP_LIMIT, name)
            self.assertLessEqual(len(blurb), arp_strings.TIP_LIMIT, name)
            out = arp_strings.compose_tip(reason, blurb)
            checked += 1
            self.assertLessEqual(len(out), arp_strings.TIP_LIMIT,
                                 "%s composes to %d: %s" % (name, len(out), out))
            self.assertEqual(arp_strings.tip(out), out, "%s is not its own fixed point" % name)
            # The blurb is present complete or not present: nothing that reads as a cut sentence.
            if arp_strings.TIP_JOIN in out:
                self.assertEqual(out.split(arp_strings.TIP_JOIN, 1)[1], blurb,
                                 "%s prints a truncated blurb: %r" % (name, out))
            else:
                self.assertEqual(out, arp_strings.tip(reason), name)
        self.assertGreaterEqual(checked, 40,
                                "only %d rows ever take a gate sentence, so this walk proved "
                                "almost nothing" % checked)


class DisplayTokenTest(unittest.TestCase):
    """The display half of a token, and nothing else."""

    def test_the_shipped_caps_table(self):
        expected = {
            "pcf": "PCF", "pcss": "PCSS", "vsm": "VSM",
            "aces": "ACES", "smaa": "SMAA", "taa": "TAA",
            "gtao": "GTAO", "dfao": "DFAO",
            "reinhard": "Reinhard", "filmic": "Filmic", "none": "None",
        }
        self.assertEqual(arp_strings.DISPLAY_TOKENS, expected)

    def test_an_abbreviation_reads_in_caps(self):
        # The complaint 10.113 answers: the Shadow Filter row was the one place in the panel
        # that printed lower case, while the heading over the AO groups printed their caps
        # straight out of params.GROUP_TITLES.  The two lanes now agree.
        params = _arp_params()
        self.assertEqual(arp_strings.display_token("pcf"), "PCF")
        self.assertEqual(arp_strings.display_token("gtao"), params.GROUP_TITLES["gtao"])
        self.assertEqual(arp_strings.display_token("dfao"), params.GROUP_TITLES["dfao"])
        self.assertEqual(arp_strings.display_token("taa"), params.GROUP_TITLES["taa"])

    def test_an_unknown_token_is_returned_unchanged(self):
        # A table that renames what it does not know would swallow the day the grammar grows a
        # filter, and the panel would print a word the session never stored.
        for token in ("ssao", "fxaa", "mocha", "pcf2", "PCF", "Pcf", ""):
            self.assertEqual(arp_strings.display_token(token), token, token)

    def test_a_non_string_passes_through_untouched(self):
        # A count row hands over the int its combo carried as item data.
        for value in (512, 4, 0, None, 1.5):
            self.assertIs(arp_strings.display_token(value), value)

    def test_the_display_text_is_not_the_value(self):
        # The pair 10.113 keeps apart: display may normalise case, the stored value may not.
        params = _arp_params()
        for name in params.ARP_PARAM_NAMES:
            spec = params.spec(name)
            if spec.kind != params.MODE:
                continue
            for token in spec.choices:
                shown = arp_strings.display_token(token)
                self.assertEqual(params.format_value(name, token), token,
                                 "%s: format_value stopped answering the raw token" % name)
                self.assertEqual(params.coerce(name, token), token)
                # Handing the displayed text back to params must land on the token it came
                # from, so even a panel that mistook display for value cannot corrupt a frame.
                self.assertEqual(params.coerce(name, shown), token,
                                 "%s: %r does not fold back to %r" % (name, shown, token))

    def test_display_value_delegates_to_the_table_then_to_the_caps(self):
        params = _arp_params()
        self.assertEqual(arp_strings.display_value("shadow.mode", "pcf"), "PCF")
        self.assertEqual(arp_strings.display_value("tone.operator", "aces"), "ACES")
        self.assertEqual(arp_strings.display_value("shadow.mode", "VSM"), "VSM")
        # Not a MODE row: format_value's own spelling survives, so a bool is still "true".
        self.assertEqual(arp_strings.display_value("shadow.enable", True), "true")
        self.assertEqual(arp_strings.display_value("shadow.resolution", 1024), "1024")
        self.assertEqual(params.format_value("shadow.mode", "pcf"), "pcf")

    def test_display_value_and_format_value_agree_except_on_case_of_a_declared_token(self):
        # display_value differs from format_value in exactly one situation: the value is a token
        # the caps table carries.  Everywhere else -- a bool, a count, a colour triple, a
        # direction -- the two answers are the same bytes, so the panel cannot quietly reword a
        # number it was asked to print.
        params = _arp_params()
        reworded = []
        for name in params.ARP_PARAM_NAMES:
            spec = params.spec(name)
            values = (list(spec.choices) if spec.kind in (params.MODE, params.COUNT)
                      else [spec.default])
            for value in values:
                spelled = params.format_value(name, value)
                shown = arp_strings.display_value(name, value)
                self.assertEqual(shown.lower(), spelled.lower(),
                                 "%s: %r is %r changed beyond case" % (name, shown, spelled))
                if shown != spelled:
                    reworded.append((name, spelled, shown))
                    self.assertIn(spelled, arp_strings.DISPLAY_TOKENS,
                                  "%s: display rewrote a token the table does not carry" % name)
        self.assertEqual(sorted(reworded), [
            ("shadow.mode", "pcf", "PCF"),
            ("shadow.mode", "pcss", "PCSS"),
            ("shadow.mode", "vsm", "VSM"),
            ("tone.operator", "aces", "ACES"),
            ("tone.operator", "filmic", "Filmic"),
            ("tone.operator", "none", "None"),
            ("tone.operator", "reinhard", "Reinhard"),
        ], "the rows whose display moved off the stored token changed shape")


class TokenVocabularyTest(unittest.TestCase):
    """``display_token`` renames words ``params`` owns and only those."""

    @classmethod
    def setUpClass(cls):
        cls.params = _arp_params()

    def _vocabulary(self):
        params = self.params
        words = set(params.SHADOW_MODE_CODE) | set(params.TONE_OPERATOR_CODE)
        words |= set(params.ARP_GROUPS)
        words |= {name.split(".")[0] for name in params.ARP_PARAM_NAMES}
        return words

    def test_every_mapped_key_is_a_word_the_grammar_carries(self):
        # The forward half of the rule: this table cannot invent a token.
        missing = sorted(k for k in arp_strings.DISPLAY_TOKENS if k not in self._vocabulary())
        self.assertEqual(missing, [],
                         "DISPLAY_TOKENS holds words params.py does not carry: %s" % missing)

    def test_every_token_params_encodes_is_in_the_table(self):
        # The other half: no token that reaches a shader as an integer is left to print in
        # lower case.  These two dicts are the ABI, so the sweep is the ABI.
        for token in sorted(set(self.params.SHADOW_MODE_CODE) | set(self.params.TONE_OPERATOR_CODE)):
            self.assertIn(token, arp_strings.DISPLAY_TOKENS,
                          "%s is encoded by params but not displayed by the panel" % token)

    def test_a_token_params_would_refuse_is_handed_back_as_it_arrived(self):
        # Table driven, and the refusals are read out of params rather than asserted about it:
        # a string counts as refused only when every MODE row turns it down.  This is the
        # direction a filter the table has never heard of has to be safe in -- display may not
        # rename what the grammar does not carry, or the panel prints a word no session stores.
        params = self.params
        mode_rows = [n for n in params.ARP_PARAM_NAMES if params.spec(n).kind == params.MODE]
        self.assertTrue(mode_rows, "the table carries no MODE row to refuse against")
        rejects = ["ssao", "fxaa", "nfaa", "moore", "pcf_", "yes", "0", "auto", "hard", "soft"]
        for token in rejects:
            accepted = [n for n in mode_rows if self._accepts(n, token)]
            self.assertEqual(accepted, [], "%r is accepted by %s" % (token, accepted))
            self.assertEqual(arp_strings.display_token(token), token,
                             "%r is refused by params and display_token still changed it"
                             % token)

    def _accepts(self, name, token):
        try:
            self.params.coerce(name, token)
        except ValueError:
            return False
        return True

    def test_the_table_is_keyed_on_the_stored_spelling(self):
        # params folds case and space on the way in, so "PCF" is a value the grammar takes;
        # what it stores is "pcf".  Keying the display table on the stored spelling is what
        # makes display_token a function of a row's value rather than of how a caller typed it,
        # and it is why an already-capitalized text is handed straight back.
        for token in arp_strings.DISPLAY_TOKENS:
            self.assertEqual(token, token.strip().lower(), token)
        for token in ("PCF", "None", "pcf ", "ACES"):
            self.assertEqual(arp_strings.display_token(token), token, token)

    def test_the_two_abi_tables_are_still_lower_case(self):
        # tests/test_static_rules.py compares README's choice cells against format_value, and
        # abi.py packs the same strings; both stay true only while the tokens do not move.
        for table in (self.params.SHADOW_MODE_CODE, self.params.TONE_OPERATOR_CODE):
            for token in table:
                self.assertEqual(token, token.lower())
                self.assertTrue(token.isascii())


class ModuleHygieneTest(unittest.TestCase):
    """The two boundaries the module has to keep while it is nobody's dependency."""

    @classmethod
    def setUpClass(cls):
        with open(MODULE_PATH, "r", encoding="utf-8") as handle:
            cls.source = handle.read()
        cls.tree = ast.parse(cls.source, filename=MODULE_PATH)

    def test_no_module_scope_import_of_render(self):
        # Contract section 7: ui may not reach render at import time, and a string helper is
        # exactly the file someone is tempted to break that rule in, because it "only" wants
        # format_value.
        offenders = []
        for node in self.tree.body:
            if isinstance(node, ast.ImportFrom):
                if (node.module or "").startswith("atreeviewer.render"):
                    offenders.append("line %d: from %s" % (node.lineno, node.module))
            elif isinstance(node, ast.Import):
                for alias in node.names:
                    if alias.name.startswith("atreeviewer.render"):
                        offenders.append("line %d: import %s" % (node.lineno, alias.name))
        self.assertEqual(offenders, [],
                         "arp_strings imports render at module scope: " + "; ".join(offenders))
        # And the lazy door really is a door: the module answers without one.
        self.assertTrue(callable(arp_strings.display_value))

    def test_every_top_level_binding_is_a_future_or_typing_import(self):
        for node in self.tree.body:
            if isinstance(node, ast.ImportFrom):
                self.assertIn(node.module, ("__future__", "typing"),
                              "line %d imports %s at module scope" % (node.lineno, node.module))
            elif isinstance(node, ast.Import):
                for alias in node.names:
                    self.assertEqual(alias.name, "typing",
                                     "line %d imports %s at module scope" % (node.lineno, alias.name))

    def test_the_shipped_api_is_the_ruled_shape(self):
        for name in ("TIP_LIMIT", "DISPLAY_TOKENS", "ELLIPSIS", "TIP_JOIN"):
            self.assertTrue(hasattr(arp_strings, name), name)
        for name in ("one_line", "tip", "compose_tip", "display_token", "display_value"):
            member = getattr(arp_strings, name, None)
            self.assertTrue(callable(member), "%s is not callable" % name)
        self.assertEqual(arp_strings.tip.__defaults__, (arp_strings.TIP_LIMIT,),
                         "tip's ceiling must default to TIP_LIMIT, not a private copy")
        self.assertEqual(arp_strings.one_line.__defaults__, (arp_strings.TIP_LIMIT,))
        self.assertEqual(arp_strings.compose_tip.__defaults__, (arp_strings.TIP_LIMIT,))

    def test_the_file_is_ascii(self):
        # Repository rule, restated here because this module's whole job is text that reaches
        # the screen, and a typographic ellipsis is the one edit that would look like an
        # improvement and break tools/check_ascii.py.
        for index, line in enumerate(self.source.splitlines(), 1):
            self.assertTrue(line.isascii(), "line %d holds a byte above 0x7F" % index)

    def test_the_module_imports_nothing_at_module_scope_beyond_typing(self):
        # A helper the panel needs at build time must not drag Qt in with it either.
        for node in ast.walk(self.tree):
            if isinstance(node, (ast.Import, ast.ImportFrom)):
                origin = getattr(node, "module", None) or ""
                names = [a.name for a in node.names]
                for banned in ("PySide6", "wgpu", "numpy"):
                    if origin.startswith(banned) or any(n.startswith(banned) for n in names):
                        self.fail("line %d imports %s" % (node.lineno, banned))


if __name__ == "__main__":  # pragma: no cover
    unittest.main()
