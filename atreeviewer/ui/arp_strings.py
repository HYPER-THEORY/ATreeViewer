"""The strings the Advanced Render panel shows, and the rules that bound them.

Owner: dev6, CONTRACT.md 10.113.  This module is the single place a panel string is
made safe to put on screen, so the rules are stated once and every panel reads them
from here instead of each inventing its own cut.

Three defects are what the ruling closes, and each has a function here rather than a
comment:

* a tooltip copied verbatim from ``params.ARP_PARAM``'s ``description`` can be longer
  than the panel that shows it.  Measured on the shipped table: 50 parameters, 47 of
  them with a description over 80 characters, the longest ``vis.cells`` at 2817.  The
  table's prose is the documentation and stays whole; :func:`tip` is what the panel
  prints of it.
* a mode combo prints the stored token, so the ``shadow.mode`` row reads ``pcf`` in
  lower case while every heading the same panel prints reads ``GTAO``, ``DFAO`` and
  ``TAA`` -- the caps ``params.GROUP_TITLES`` already hands out.  :func:`display_token`
  is the display half for a choice cell, and :func:`tip` runs the same caps over the prose
  a hover shows, because ``params.gate_reason`` writes "Filter is set to vsm"; both are
  display only: the token is the CLI
  grammar and the ABI encoding (``params.SHADOW_MODE_CODE``,
  ``params.TONE_OPERATOR_CODE``), so ``params.format_value`` keeps answering ``pcf`` and
  the combo keeps storing what it was handed.  ``tests/test_static_rules.py`` compares
  ``README.md``'s choice cells against ``format_value``, and
  ``tests/test_advrender_panel.py`` reads a combo's choice back as the table's token;
  both stay true because nothing here touches the value lane.
* prose stacked in a layout.  There is no function for that here, because the ruling is
  that a panel builds none.

Contract section 7 keeps ``atreeviewer.render`` out of every ``ui`` module at import
time, so :func:`_params` imports the table on call and nothing is imported from it at
module scope.  ``typing`` is the only import here, and it is only for the annotations.
"""

from __future__ import annotations

from typing import Any, Dict, List

#: The ceiling on one tooltip, in characters.  Rule, not preference: CONTRACT.md 10.113
#: fixes the number so a row cannot grow a paragraph by drifting a local constant, and so
#: a test can ask the question of every control on every panel with one comparison.
TIP_LIMIT = 80

#: The cut marker.  Exactly three ASCII dots, because Qt has no ellipsis of its own and a
#: typographic one would be a byte above 0x7F in a tree that keeps every source ASCII.
ELLIPSIS = "..."

#: The separator :func:`compose_tip` puts between a verdict and the words the control was
#: built with.  The same two dashes :mod:`.advanced_render` has always used, so a tooltip
#: that predates this file and one that does not read alike.
TIP_JOIN = " -- "

#: Punctuation a word-boundary cut can leave stranded at the end of a line.  A comma is the
#: case the rule names; the rest dangle the same way, and a cut that lands on a colon or a
#: dash leaves the reader looking for the half that is not coming.  The period is here so the
#: line ends in three dots and not four: a full stop immediately before the marker claims two
#: different endings for one sentence.
_DANGLING = ",;:-."

_params = None  # type: Any


def _params_module() -> Any:
    """``atreeviewer.render.advrender.params``, imported on the first call.

    Contract section 7, and the same shape :func:`atreeviewer.ui.advanced_render.arp_params`
    uses for the same reason: the table is readable on a tree with no GUI and no GPU, and a
    module under ``ui`` must not be the thing that makes it import Qt's neighbourhood.
    """
    global _params
    if _params is None:
        from atreeviewer.render.advrender import params as module
        _params = module
    return _params


def _fold(value: Any) -> str:
    """``value`` as one run of single-spaced text, with nothing at either end.

    Every entry point here starts with this, because the length rule and the word rule are
    both meaningless against a string whose whitespace the caller has not settled: a
    description written across eight source lines arrives with newlines and their indents,
    and cutting it before folding would spend characters on the layout of ``params.py``.
    """
    return " ".join(str(value if value is not None else "").split())


def _escape(value: str) -> str:
    """Non-ASCII bytes named rather than shown, so the panel stays ASCII.

    :mod:`.advanced_render` already washes its lines this way: a table entry that grows a
    typographic character must not be the reason ``tools/check_ascii.py``'s rule reaches the
    screen.  The escaping runs before any cutting, because it changes the length and a
    ``\\uXXXX`` name cut in half is a character nobody wrote.
    """
    if value.isascii():
        return value
    return value.encode("ascii", "backslashreplace").decode("ascii")


def _word_cut(folded: str, limit: int) -> str:
    """The longest whole-word prefix of ``folded`` that fits ``limit`` with the marker.

    Returns ``""`` when the very first word does not fit, which is the only case where a
    caller has to choose between the ceiling and the word rule.  The ceiling wins: a panel
    that grows past its tooltip is the bug this file exists for, and a half-word is a
    sentence about something the table never said.
    """
    if len(folded) <= limit:
        return folded
    room = limit - len(ELLIPSIS)
    if room < 1:
        return ""
    window = folded[:room]
    if folded[room:room + 1] == " ":
        # The window stopped exactly on a space, so nothing is being split.
        cut = window
    else:
        head, sep, _tail = window.rpartition(" ")
        cut = head if sep else ""
    cut = cut.rstrip(_DANGLING).rstrip()
    return cut


def tip(text: str, limit: int = TIP_LIMIT) -> str:
    """One bounded tooltip: ``text`` folded, then cut at the last whole word that fits.

    The result is never longer than ``limit``, never ends inside a word, never ends on a
    dangling comma, and ends in :data:`ELLIPSIS` exactly when something was taken away.
    It is idempotent -- ``tip(tip(x)) == tip(x)`` -- because the only change a second pass
    could make is a cut, and a line already inside the ceiling is not cut again.  That
    matters: the panel recomputes marks on every write, and on a row whose tooltip came
    from here the recompute has to be a no-op rather than a slow erosion of the sentence.

    A ``limit`` below :data:`TIP_LIMIT` is a caller's own measure; a ``limit`` too small to
    hold the marker and one word is answered with the marker alone, and no string of any
    length is ever shortened below the ceiling by refusing to say anything at all.

    The case wash runs first, ahead of any cut: :func:`display_sentence` decides what a sentence
    *says* and this function only decides how long it is, so the two cannot disagree about which
    characters count toward ``limit``.  It also keeps the cut honest -- an abbreviation is four or
    five characters either way, so capitalising cannot move a word across the boundary.
    """
    folded = display_sentence(text)
    if len(folded) <= limit:
        return folded
    cut = _word_cut(folded, limit)
    if not cut:
        # No whole word fits.  Say only that there was something to say.
        return ELLIPSIS[:limit] if limit > 0 else ""
    return cut + ELLIPSIS


def one_line(value: Any, limit: int = TIP_LIMIT) -> str:
    """Any value folded into one bounded ASCII line -- a status bar, a log, a tooltip.

    :func:`tip` takes the string a table wrote; this takes whatever a call produced, which
    is the shape a refusal, a ``CommandError`` or a number arrives in.  The fold and the
    escape are the same two washes :mod:`.advanced_render` uses for its own lines, and the
    ceiling is the same word-boundary cut, so a value that reaches both lanes is cut the
    same way by both.
    """
    return tip(_escape(_fold(value)), limit)


#: token -> the text the panel shows.  Keys are the exact strings in
#: ``params.SHADOW_MODE_CODE`` and ``params.TONE_OPERATOR_CODE`` -- the two token tables
#: that reach a shader as an integer -- plus the four algorithm abbreviations the table
#: uses as key prefixes (``smaa.threshold``, ``taa.enable``, ``gtao.enable``,
#: ``dfao.enable``), so an abbreviation reads the same in a choice cell as it does in the
#: heading ``params.GROUP_TITLES`` already prints for it.  Values are never fed back to
#: ``params``: this is the display half only.
DISPLAY_TOKENS = {
    "pcf": "PCF",
    "pcss": "PCSS",
    "vsm": "VSM",
    "aces": "ACES",
    "smaa": "SMAA",
    "taa": "TAA",
    "gtao": "GTAO",
    "dfao": "DFAO",
    "reinhard": "Reinhard",
    "filmic": "Filmic",
    "none": "None",
}  # type: Dict[str, str]

#: The part of :data:`DISPLAY_TOKENS` that is an *abbreviation* rather than a word: the entries
#: whose display form is all capitals.  ``Reinhard``, ``Filmic`` and ``None`` are the other kind,
#: and prose uses them mid clause ("the far side of a thin caster", "none of them is on"), so
#: :func:`display_sentence` leaves their case to the writer instead of inventing a capitalisation
#: rule it was never given.  Derived from the map rather than written beside it, so a token added
#: to :data:`DISPLAY_TOKENS` in caps joins this set without anyone remembering to.
ABBREVIATIONS = tuple(token for token, shown in DISPLAY_TOKENS.items() if shown.isupper())

_ABBREVIATION_FORMS = {token: DISPLAY_TOKENS[token] for token in ABBREVIATIONS}


def _word_char(ch: str) -> bool:
    """Whether ``ch`` continues a word.  The ASCII set, since :func:`_escape` ran first."""
    return ch.isalnum() or ch == "_"


def _capitalise_abbreviations(line: str) -> str:
    """``line`` with every whole word that is an abbreviation shown in the panel's caps.

    The rule, stated because defect 9 turns on it: **a word run, matched exactly and in lower
    case, replaced by its display form.**  A word run is maximal -- it stops only at a character
    that is not a letter, a digit or an underscore -- so ``vsm`` inside ``vsm_blur`` is one word
    equal to no key of :data:`_ABBREVIATION_FORMS` and comes back untouched, and so does ``tax``
    or ``tavsm``.  Upper-case and mixed-case spellings are left alone for the same reason they
    are not looked up: ``PCF`` is not a key, and a heading the table already writes in caps cannot
    be improved by a second pass over it.  That makes the wash idempotent, which the panel needs:
    :meth:`atreeviewer.ui.advanced_render._Row` recomputes every tooltip on every write.

    Scanned rather than matched because ``re`` stays out of this file -- the hygiene pin in
    ``tests/test_static_rules.py`` reads the module's import list, and this file has to build on a
    tree with nothing to spare.
    """
    out = []  # type: List[str]
    index = 0
    length = len(line)
    while index < length:
        if _word_char(line[index]):
            end = index
            while end < length and _word_char(line[end]):
                end += 1
            word = line[index:end]
            out.append(_ABBREVIATION_FORMS.get(word, word))
            index = end
        else:
            out.append(line[index])
            index += 1
    return "".join(out)


def display_sentence(text: Any) -> str:
    """A whole sentence in the words and case the panel prints -- a wash, not a rewrite.

    One mechanical thing and nothing else, so the sentence a person reads is still the sentence the
    table wrote: every abbreviation the panel capitalises in a heading and in a choice cell is
    capitalised here too (``Filter is set to vsm`` reads ``Filter is set to VSM``, matching
    ``params.GROUP_TITLES``' ``GTAO`` and ``DFAO`` and :func:`display_token`'s ``VSM`).  The reason
    it belongs here rather than at the join site is that a tooltip is assembled in three places and
    read back from one: :func:`tip` bounds a row's own sentence, :func:`compose_tip` bounds a verdict
    plus that sentence, and :mod:`.advanced_render` hands both straight to Qt, so a caller-side wash
    has three call sites to remember and the tests derive their expectations from these functions.
    :func:`params.gate_reason` keeps answering with the lowercase token, and so does the ``arpInert``
    property, which carries the table's sentence verbatim; the panel's accessible description is this
    function's own output (:meth:`.advanced_render.AdvancedRenderTab._mark_row`), so a reader hears
    the washed words.

    Idempotent, and bounded by nothing -- this fixes what a sentence *says*, :func:`tip` fixes how
    long it is, and a caller that wants both asks for them in that order.
    """
    return _capitalise_abbreviations(_escape(_fold(text)))


def display_token(token: Any) -> str:
    """The text a token is shown as.  Unknown, and a token gains no new meaning.

    Anything not in :data:`DISPLAY_TOKENS` is handed back as it arrived.  That is the
    load-bearing half of the function: a table that renames what it does not know would
    hide a token the day the grammar grows one, and a combo whose choice cell says
    something other than what the session stored is the exact bug the caps change exists
    to stop, in the opposite direction.

    A non-string passes through untouched, because a count row's ``512`` arrives here as an
    ``int`` and rendering it as text would be this function's decision rather than the
    caller's.  The annotation says ``str`` for the common path; the pass-through is the
    documented exception.
    """
    if not isinstance(token, str):
        return token  # type: ignore[return-value]
    return DISPLAY_TOKENS.get(token, token)


def display_value(name: str, value: Any) -> str:
    """What the panel prints for parameter ``name`` holding ``value``.

    ``params.format_value`` first, because that is the one place the table says how a value
    is spelled -- a bool as ``true``, a colour as a comma triple, a count as digits -- and
    then :func:`display_token`, because the only thing the display adds is the caps an
    abbreviation should have had anyway.  A token is not a name's business here and neither
    is a range: a row asks for its text, and this returns the table's text with its case
    fixed.  Refusals are not caught: ``name`` has to be a declared key, and a panel that
    invents one has a bug to find, not a string to print.
    """
    return display_token(_params_module().format_value(name, value))


def compose_tip(reason: str, blurb: str, limit: int = TIP_LIMIT) -> str:
    """A gate verdict and a control's own words as one tooltip of at most ``limit``.

    The reason comes first and keeps every character it can, because it is the answer to
    the question the person is actually asking -- "why did dragging this do nothing" --
    while the blurb is the description of a control that is already visible.

    When the pair does not fit, **the blurb goes whole rather than in pieces**: the result is
    the reason alone, not the reason with a truncated blurb after it.  That is a measured
    choice and not a taste.  A gate sentence is 36 to 71 characters and a hint is 45 to 71, so
    the shortest pair the shipped table can form is 85 characters against an 80 ceiling, and
    across all 1024 reachable switch states **none of the 49 gated rows** has a pair that fits.
    A budgeted cut therefore never trims a tail -- it amputates one: the blurb gets 5 to 40
    characters (mean 25.8) and 48 of the 49 come back as a fragment that stops mid sentence.
    Truncating is the failure :func:`atreeviewer.ui.advanced_render.row_sentence` was written to
    remove ("a sentence the panel truncated is a sentence the table never said"), and applying it
    to the blurb while forbidding it on the row description would be inconsistent twice over --
    it is also the half that costs the reader less, because a blurb describes a control the row
    cannot currently use and the same sentence returns the moment the row is live.

    The reason is only cut when it cannot meet the ceiling by itself, which is the one case where
    nothing else could be dropped to save it; :func:`tip` guarantees the result still fits.

    Empty halves are handled rather than joined: an empty reason yields the blurb, an empty blurb
    yields the reason, and no trailing :data:`TIP_JOIN` is ever left behind, because
    :meth:`atreeviewer.ui.advanced_render._Row` shares one tooltip between a slider and its field
    and only one of the two lanes always has something to say.
    """
    head = display_sentence(reason)
    tail = display_sentence(blurb)
    if not head:
        return tip(tail, limit)
    if not tail:
        return tip(head, limit)
    joined = head + TIP_JOIN + tail
    if len(joined) <= limit:
        return joined
    # The blurb is the discardable half, and it is dropped whole: no fragment is printed.
    return tip(head, limit)
