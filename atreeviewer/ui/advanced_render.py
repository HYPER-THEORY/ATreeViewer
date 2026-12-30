"""Advanced Render (ARP) parameter panel (owner dev7).

SPEC.md section 8 asks this file for one thing above all others: the panel is a *view of
the parameter table*, never a second copy of it.  Every row, every label, every range,
every default and every tooltip comes out of ``render/advrender/params.py``, so the panel
cannot ship a control whose default disagrees with the CLI verb that writes the same key,
and a parameter added there appears here without an edit to this file.

Layering, which is what the shape of this module is
    * Contract section 7 keeps ``render`` Qt free and ``params.py`` import-free, so the
      table is reached by :func:`arp_params` at call time rather than at module scope --
      the same route :mod:`.facade` uses for ``render.channels``.
    * ``ui`` may talk to the session, the session may not talk to ``ui``: every value
      leaves this widget through the facade doors SPEC 7.4 names, and nothing here reaches
      for a renderer, a camera or a ``mark_dirty`` of its own.  The panel asks for a frame
      by emitting :attr:`AdvancedRenderTab.frames_requested`; the window decides which
      viewport owes one.
    * **No parameter value is ever written to** :class:`QSettings`.  This repository
      persists exactly one thing about a window -- the dock arrangement -- and a stored
      ARP state would be a second authority that outlives the session it described.  The
      panel keeps its values in Python, on the widget, for the life of the tab.

What the controls own, and what they only display
    A control displays a value and hands back what it was given; it decides nothing.
    Reading is :func:`params.coerce` (the same validator the CLI runs, so a widget cannot
    express a value the verb would refuse), and the textual form of a value is
    :func:`params.format_value`, which is what the reset mark's tooltip, the choice rows
    and :meth:`AdvancedRenderTab.displayed` print.  A change goes to the session and the
    session's answer is what stays on screen:

    * taken (``applied`` or ``pending``) -> the value the session stored is written back
      into the row, and :attr:`frames_requested` asks the window for the next frame;
    * refused (the door raised, or answered that nothing took it) -> the row is put back
      to the last value the session confirmed, and the one line reason is emitted on
      :attr:`error` for the status bar.

    That rollback is the reason the panel keeps :attr:`_confirmed` at all: a slider dragged
    to an illegal value must not stay where the mouse left it, because the picture on
    screen is the session's and the control has to describe that picture.

A write made elsewhere moves the row
    The panel is a view, so it cannot be the only writer.  :meth:`AdvancedRenderTab._follow_session`
    subscribes to the session's ``arp`` broadcast through ``add_listener`` -- a door the session
    always has, since :func:`.facade.wrap_controller` hands a real controller back untouched -- and
    one arriving event re-reads every row from ``arp_state()``.  Three brakes keep that from becoming
    a loop or a leak: :attr:`_applying` counts the panel's own command in flight, so the echo of a
    write this widget made costs no second read; :attr:`_syncing` covers the read itself; and
    :attr:`_disposed` stops a panel that was released but is still alive in Qt.  The callback is held
    over a :class:`weakref.ref`, which is what leaves the panel free of the reference cycle a plain
    closure would create, and :meth:`dispose` takes it back off -- as does :meth:`set_controller`
    when the reference moves.  A session without the door is used as before: the row is refreshed on
    show, on attach and after every command this panel sends.

    The same reason puts :meth:`sync_from_session` in :meth:`__init__` rather than only in
    :meth:`~PySide6.QtWidgets.QWidget.showEvent`: a panel mounted over a session that has already been
    driven displays that session from its first paint, and a window that is never shown -- a test, a
    scripted launch, a snapshot taken before the first event loop -- would otherwise report the table's
    defaults while the verb, the controller and the renderer all agree on something else.

Sections come from the table, not from a list here
    ``params.ARP_GROUPS`` is walked in declaration order and folded into the four headings
    the product asks for: the master switch, the ground plane, the lighting, and one
    "Render Settings" heading under which every remaining group is one sub-section with
    its own ``Enable`` row and its parameters.  ``params.GROUP_TITLES`` supplies each
    heading verbatim.  A section with a single group is not given a second heading of the
    same words.

    The headings are :class:`atreeviewer.ui.arp_sections.SectionHeader` widgets, so each one
    folds: a press takes its rows out of the list and :meth:`AdvancedRenderTab.section_keys`
    is the door a caller uses to ask what is there.  Each heading wears the count of rows its
    press hides on its right edge, and the fold survives a rebuild: a panel released by
    :meth:`MainWindow.close_tab` and built again on the next click opens every block in the
    state the person left it, from a process-memory table (:data:`_FOLD_MEMORY`) -- fold state
    is layout, not a parameter value, so the no-QSettings rule still holds.  A section and its
    sub-sections are two levels of the same object, differing only in ink and indent, which is
    what lets the hierarchy read as the table's rather than as this file's opinion of it.
    Folding costs a row nothing it already had -- the indent, the band and the right edge belong
    to the row, so a shut section is the same list with the lines taken out.

A row's name on screen, and its name to a screen reader
    The two are deliberately not the same string.  The column prints ``params.label`` in the one
    or two words the 150 px measure holds, and the heading above the block finishes the sentence --
    "Power" under ``GTAO`` is the copy the owner pinned and
    :mod:`tests.test_advrender_shading` defends.  A heading is pixels, so it reaches nobody who
    cannot see it, and :meth:`AdvancedRenderTab._add_row` used to hand ``setAccessibleName`` the
    same bare label: the tree carried three sliders called Power, three marks called Reset Power,
    two each of Radius, Resolution, Samples and Steps, and forty number fields called nothing.
    :func:`accessible_row_name` therefore composes the block into the *name* -- "Power, GTAO",
    "Reset Power, GTAO", "Power value, GTAO" -- and drops the clause where the label already spells
    the heading out, so "Enable GTAO" stays "Enable GTAO".  Nothing visible moves: the clause is a
    comma clause on a string no widget paints, and
    :meth:`tests.test_advrender_panel.TestAccessibleNamesCarryTheirBlock.test_the_visible_column_still_prints_the_bare_label`
    is what keeps it that way.

One line per row, and what that costs
    A row is :data:`ROW_INDENT` of heading air, a :data:`ROW_LABEL_W` name column, the
    controls and the way back, all inside a :data:`ROW_BAND_H` band, and it never wraps.  The
    name column is a module constant and not a per-row measure because the whole point of it
    is that fifty rows agree: every control ends on the same x.  A direction or a colour is
    the one row that cannot afford three separate spin boxes at that width -- a themed field
    with its own button column cannot go under about 119 px, so three of them want 357 px of
    the roughly 80 px left after the label -- so :class:`_VectorField` is one widget holding
    three buttonless cells behind one shared arrow strip it paints itself.  The cells are
    laid out by hand in :meth:`_VectorField.resizeEvent` because a box layout cannot divide a
    remainder evenly and the three boxes have to read as one control of equal thirds.  Every
    vector row pays for the picker chip's column whether it has a chip or not -- a direction
    row carries a spacer where a colour row's swatch sits -- so the four vector fields span one
    x range and their X, Y and Z boxes form four rows of three aligned columns.

Why the tab is lazily created instead of created and hidden
    SPEC 8 and the measured behaviour of :meth:`.dock_manager.DockManager.restore`: the
    manager writes ``dock/visible`` and ``dock/order`` for every panel it knows about, and
    a panel that exists but is hidden is put back on screen by the ``uncovered`` branch of
    ``restore``.  So "created then hidden" does not survive a restart -- it becomes
    "shown".  The only arrangement that cannot be revived is one that was never built, so
    the shell creates this panel on the first Tabs menu click and never at startup.  The
    title bar's button is the other half of the same ruling (10.42): it hides a panel that
    exists, which keeps these rows and their values; the only unmount is
    :meth:`MainWindow.close_tab`, which calls :meth:`AdvancedRenderTab.dispose`.

What the panel says, and where it says it
    The panel prints no paragraphs.  A panel is controls and headings; an explanation has three
    legal homes and none of them is a label stacked in the layout: the tooltip (in place, under the
    pointer that needed it), the status bar (one line, following an action), or the documentation
    (where long text lives).  Every sentence this file puts beside a row is one row's sentence, one
    line, and written for somebody who has never opened the source -- :func:`row_sentence` for what a
    row says about itself, ``params.gate_reason`` for why it cannot act yet, :func:`quiet_mark` for
    why an act reaches no pixel.  Ruling 10.113 of ``docs/CONTRACT.md`` writes the rule down and
    ``tests/test_static_rules.py::ArpPanelHygieneTest`` refuses a ``setWordWrap`` label with "note" in
    its name, which is the shape a paragraph arrives in.

What is inert under ARP, and which row says it
    Contract 10.3 forbids a switch that does nothing quietly.  Two shipped-viewport routes do not
    survive an ARP frame at all -- the visualization channel selection, because the ARP shading pass
    resolves the material table itself so there is no single channel to display, and the debug
    layers, because they are drawn from the shipped pipeline's own buffers and an ARP frame never
    writes them.  That is a fact about the pipeline rather than about any row of this panel, so it is
    stated here in the documentation and nowhere in the layout: the renderer's own inertness lane is
    ``fidelity_notes()["arp"]``, and the two ``INERT_NOTES`` strings and ``MASTER_OFF_NOTE`` that used
    to sit under the rows are deleted, not shortened.

    The far more common case is a row of *this* panel that cannot have an effect yet, and it belongs
    to the row.  Most ARP keys sit behind a switch: the ground rows behind
    ``ground.enable``, the shadow rows behind ``shadow.enable``, the VSM lanes behind
    ``shadow.mode`` being vsm, the history and the clamp behind ``taa.enable`` -- and SMAA
    behind ``taa.enable`` being off, which is why its threshold is dim in the state the table
    ships with.  ``params.ARP_GATES`` is that graph; :meth:`AdvancedRenderTab._refresh_gates`
    marks every row the current state holds back, in three places at once: the name column
    dims, every control's tooltip opens with the sentence from ``params.gate_reason`` -- which
    names the gating control by the label the row wears and never by its key -- and a click on the
    name column asks :meth:`focus_gate` to scroll to that key and focus it.  There is no summary line
    under the rows: a person holding one slider wants that row's answer, and a paragraph about forty
    nine rows makes them read forty eight others to find it.

    Nothing on this panel is ever disabled, and the reason is the rule itself: a greyed control
    whose explanation the user cannot reach is worse than a live one that says what it waits
    for.  The rows stay editable so a state can be arranged before the switch that reads it is
    turned on -- the session accepts and stores such a value either way -- and the marks are
    recomputed from the table on every write, so flipping a parent is all it takes for its
    children to light up.  This file never calls ``setEnabled`` on a row, and every sentence it
    writes for itself is a gate mark or a quiet mark -- the second lane, described next.

    A gate answer is not the whole question.  ``params.ARP_GATES`` says whether a pass *reads* a
    key; it cannot say whether the value survives the pass that reads it, and the second question is
    the one a person is asking while they drag a slider and watch nothing move.  So every row carries
    a second, panel-written verdict -- :meth:`AdvancedRenderTab.is_quiet` -- for the cases the
    first lane cannot reach:

    * the key has no slot in the uniform, read live off ``params.lane_map``, so the value could not
      reach a shader even with every switch up -- the row says nothing in the picture reads it yet;
    * the row is live and a composition rule can discard it (:data:`SWALLOWED_ROWS` is that lane, and
      it carries no entry today -- ``dfao.resolution`` was measured on again after the anchor tap was
      fixed and after the volume stopped inflating with ``dfao.range``, and at the acceptance framing
      its two off-default choices move 11.0432 and 10.7106 per cent of the frame's texels against
      the default, so the row is simply live);
    * the row already sits on the bound the table declares, where the control has travel in one
      direction only and an out of range value is clamped here rather than refused by the session.

    A quiet row is *not* a gated one and is not drawn like one: the name keeps its colour, because
    dimming it would claim a switch is off when the claim being made is that the picture discards the
    answer.  Everything else is the gate lane's vocabulary reused -- the tooltip opens with the
    sentence, the accessible description is the sentence, an ``arpQuiet`` widget property carries it
    for ``tools/`` and a test, and a click on the name column jumps to the switch the sentence blames,
    which an ``arpWitness`` property names.  Which keys the temporal resolve averages is a shader fact
    the table does not carry, so the panel makes no per row claim about it and no panel-wide claim
    either: a wrong per row claim is the misrepresentation this lane exists to remove.


What the panel prints, and how far (CONTRACT.md 10.113, owner dev6's module, dev4's wiring)
    Every string that reaches ``setToolTip`` leaves through :mod:`.arp_strings`, and the ceiling is
    that module's ``TIP_LIMIT`` rather than a number this file keeps a copy of.  Three doors:
    :func:`row_sentence` for a row's own sentence, :func:`_marked_tip` for a verdict plus that sentence,
    and :func:`arp_strings.tip` / :func:`arp_strings.compose_tip` for the two lines the panel writes
    for itself (a reset mark's target, an axis field's name).  A row's fallback for a control it
    builds before the hint exists -- its name, its label, its range -- takes the same fold, so no
    string reaches Qt with a tooltip that bypassed the ceiling.

    A row's sentence is ``params.ArpParam.hint``, not ``params.ArpParam.description``.  The table
    already splits the two and says why at ``params.py:112``: the hint is the UI string, bounded by
    ``HINT_LIMIT`` because it is read while the pointer stays put, and "the measurement rationale
    lives in ``description``, which no widget prints".  Copying the description was the defect --
    47 of the 50 shipped descriptions are past 80 characters, ``vis.cells`` by 2817, and the panel
    printed them through a 200-character hard cut that could land mid-word.  Measured on a built
    panel before this paragraph existed: 189 tooltips, 116 of them over the ceiling, the longest 302
    characters.  Every hint the table ships is already inside the ceiling, so the fold is a guard
    rather than a rewording, and the row says what it does instead of how it was measured.

    The verdict lane is where the ceiling actually bites.  ``params.gate_reason`` can reach 96
    characters and a quiet sentence 151, and ``compose_tip`` bounds the *whole* line, keeping the
    verdict and spending the hint first -- so a twice-gated row shows the reason and loses the hint,
    and the hint returns the moment the mark lifts.  What the cut does not lose: the full sentence is
    still the accessible description a screen reader speaks and still ``arpInert``/``arpQuiet`` for
    ``tools/`` and a test, which were never under a character limit.

    Abbreviations are display-only.  ``shadow.mode`` reads ``PCF``, ``PCSS``, ``VSM`` and
    ``tone.operator`` reads ``ACES``, ``Filmic``, ``None``, ``Reinhard``, because the same panel
    already prints ``GTAO`` and ``DFAO`` in its headings; ``itemData``, :meth:`values`,
    :meth:`displayed` and the ``arp`` verb all keep answering the lowercase token, which is the
    ``abi`` encoding and the stored spelling.  See :func:`arp_strings.display_token`.

    The same caps reach a hover, from inside the ceiling helper rather than from this file:
    :func:`params.gate_reason` writes "Filter is set to vsm" with the stored token, and
    :func:`arp_strings.tip` / :func:`arp_strings.compose_tip` capitalise a whole lower-case word
    that :data:`arp_strings.DISPLAY_TOKENS` spells in capitals before they bound the line.  That is
    why the two lanes can disagree on case and must not be joined anywhere else: the tooltip shows
    ``VSM`` while :meth:`AdvancedRenderTab.inert_reason` and the ``arpInert`` property carry the
    table's sentence exactly as written.  The accessible description a screen reader speaks takes a
    third road -- :func:`arp_strings.display_sentence` at :meth:`AdvancedRenderTab._mark_row` -- so
    it reads the washed words the tooltip does, minus the ceiling.  A wash at this join site would
    have to be repeated at every other ``tip`` call, and it would split the assertions in
    ``tests/test_advrender_panel.py``, which derive a tooltip's expected head from the raw reason.


Material for README.md (the ARP half of README is dev7's, and these facts are published under
its "ARP" heading; the list stays here because it is what the panel itself promises)
    * Tabs menu: a fourth item, "New Advanced Render", which opens the panel; the panel is
      not open at startup and its parameters are never saved between runs.
    * Closing the panel's title bar button hides it and keeps its values.  The release is
      :meth:`MainWindow.close_tab` -- the menu's "Close Active Tab" (Ctrl+W) reaches it through
      the focused panel -- and no CLI verb does: the ``tab`` grammar stops at ``hide``/``show``.
    * A row follows a write made by the ``arp`` verb or by a controller member, not only a write
      this panel made, and a panel built over a driven session comes up on that session's values.
    * Channel selection and debug layers do not apply while Advanced Render is on.  The renderer
      says so in its ``arp`` fidelity notes; the panel has no room for the sentence.
    * The analytic ground plane exists only inside Advanced Render.
    * A control whose effect is switched off elsewhere is dimmed, says which control gates it in its
      tooltip, and its name can be clicked to jump to that control.  No control on the panel is
      disabled.
    * A control that is switched on and still reaches no pixel says so too, and keeps its normal
      colour because nothing is off: the sentence names the rule that discards it -- nothing in the
      picture reads the value yet, or the row is already on the highest or lowest value the table
      allows.
"""

from __future__ import annotations

import weakref
from typing import Any, Dict, List, Optional, Tuple

from PySide6.QtCore import QEvent, QRect, QSize, Qt, QTimer, Signal
from PySide6.QtGui import QColor, QIcon, QPainter, QPixmap
from PySide6.QtWidgets import (
    QAbstractSpinBox, QCheckBox, QColorDialog, QComboBox, QDoubleSpinBox, QFrame, QHBoxLayout,
    QLabel, QScrollArea, QSizePolicy, QSlider, QToolButton, QVBoxLayout, QWidget,
)

from . import arp_sections, arp_strings, arp_vector, icons, theme
from .dock_manager import FLOOR_CLAIM, ascii_slug

#: The tab kind registered by :data:`atreeviewer.ui.main_window.TAB_KINDS`.
TAB_KIND = "advanced_render"

#: The doors SPEC 7.4 gives the panel, and the only session names this file may call.
#: They are probed with ``getattr`` because the bridge grows them in dev8's merge; before
#: that, the panel reports that the session has no such door instead of inventing one.
DOOR_SET = "set_arp_param"
DOOR_STATE = "arp_state"
DOOR_RESET = "reset_arp"

#: The session's own change door, and the event the ARP lanes travel on.  The panel reads
#: through :data:`DOOR_STATE` whenever it is shown, but a panel that is already on screen has
#: to follow a write made from the CLI or from any other route without waiting for a show, so
#: it subscribes here.  Both names are probed with ``getattr`` for the same reason as the
#: three above: a session without them is a session with one less door, not an error.
DOOR_LISTEN = "add_listener"
DOOR_UNLISTEN = "remove_listener"
ARP_EVENT = "arp"

#: Heading for the folded algorithm sections.  The per group headings come from
#: ``params.GROUP_TITLES``; this one is the panel's own, because it names a section of the
#: panel and not a group of the table.
RENDER_SETTINGS_TITLE = "Render Settings"

#: Geometry, in the same units the material editor's rows use: a name column, the shared
#: row pitch and the mark edge.  ``theme.SPACING`` is the only gap written here.
#:
#: The label column is ``150`` because that is the measure
#: :data:`atreeviewer.ui.material_editor.ROW_LABEL_W` ships, and two parameter panels that put
#: their names on different columns are one application with a crooked edge.  It is wide enough
#: for every label the table declares: measured on the secondary screen at the panel's own
#: Segoe UI 12, the widest of the fifty is ``gtao.scale`` at 99 px, so the column costs 51 px of
#: air and never a clipped word -- and a row stays one line.
ROW_LABEL_W = 150
ROW_H = theme.CONTROL_H + 2 * theme.SPACING + 2
#: The band every control on a row is built to: ``theme.CONTROL_H`` of widget between two
#: :data:`ROW_VPAD` margins.  A row whose field is 22 and whose combo is 36 is a row with two
#: baselines, and the panel's whole alignment argument rests on one horizontal line.
ROW_BAND_H = theme.CONTROL_H
ROW_VPAD = (ROW_H - ROW_BAND_H) // 2
#: How far a row's name sits inside the section's edge.  This is the x a subsection heading
#: prints its title at, so the rows line up under the heading that owns them and a section
#: heading stays one step to the left of the block it opens.  Read out of :mod:`.arp_sections`
#: rather than repeated here: the heading owns its indent, and a panel that copies the number
#: is a panel that drifts the day the heading does.
ROW_INDENT = (arp_sections.BAR_W + arp_sections.MARK_EDGE + arp_sections.LEVEL_STEP
              + arp_sections.MARK_W + arp_sections.MARK_GAP)
MARK_PX = 14
#: The one left edge every description on this panel is written from.  A row's name column used to
#: sit at whatever the row's own ``QHBoxLayout`` margins happened to be, which is how a panel drifts
#: out of column: one row adds a leading margin, the next inherits a spacing, and the left edge stops
#: being a fact about the panel.  One constant, read by every row, is what makes it one again, and
#: :meth:`AdvancedRenderTab._add_row` pairs it with an explicit ``Qt.AlignLeft | Qt.AlignVCenter`` on
#: a band exactly :data:`ROW_BAND_H` tall -- the row's content box, the same band the controls are
#: built on -- so the 50 descriptions share an edge, a centre line and a column.
#: ``tests/test_advrender_panel.py`` measures the built panel rather than trusting this.
LEFT_EDGE = 0
#: A colour picker's chip is a value readout, so it takes the mark's box and no more.
SWATCH_PX = 16
#: Direction components are edited as plain numbers.  ``params`` refuses a zero vector and
#: ``abi`` normalises, so the widget needs no bound tighter than "finite and typeable".
AXIS_LIMIT = 16.0
#: The widest a number field on this panel ever gets, in decimal places.  A row's places come
#: from :func:`_spin_places`, which is bounded here so a table entry with a long tail cannot
#: widen a row past the panel's own measure.
SPIN_PLACES = 6
#: The int resolution of a float slider.  A row with a coarse ``step`` gets fewer stops;
#: the ceiling keeps 50 rows' worth of sliders cheap to lay out and cheap to pump.
SLIDER_STOPS = 1000

# ---------------------------------------------------------------- number lane
#: The arrow column a :class:`_VectorField` buys once for its three cells.  ``icons`` needs 5 px
#: of width and 4 of height per triangle to draw one at all, and a themed spin box reserves 14,
#: so a row with three of its own spends 42 px on arrows and still cannot show three numbers.
#:
#: The strip is one term of a composite invariant the two UI files share: this strip plus a
#: :data:`_FRAME_W` on each side has to keep summing to the same 17 px that
#: :data:`arp_vector.FIELD_INSET` + :data:`arp_vector.STRIP_W` charges for the colour rows'
#: arrow column, or the two composites split the shared row width into different thirds and the
#: columns stop lining up.  ``tests/test_arp_ui_rules.py`` holds the two sums together.  The
#: strip itself stays one pixel narrower than ``arp_vector.STRIP_W`` -- here the frame costs one
#: pixel on each side, there the strip costs one more -- and that pixel is the ruled seam
#: ``test_every_number_box_of_a_role_is_one_size_across_the_panel`` in
#: ``tests/test_advrender_panel.py`` reports rather than spends.
SPIN_STRIP_W = 15
#: The floor for one vector cell.  The widest value the vector lane can hold is a direction
#: component at the axis bound -- ``-16.000``, 40 px of Segoe UI 12 at the shipped metrics, plus
#: 4 of padding and 2 of frame -- and 56 leaves room for the caret and a selection.
AXIS_FIELD_W = 56
#: A float row's field, which keeps its own buttons and so pays for them: a 23 px button column
#: inside a 1 px frame.  124 is not an opinion, it is the widest ``sizeHint`` any float row on the
#: shipped table asks for: measured on the merged tree, laid out in a shown tab on the secondary
#: screen at DPR 1.0, the 28 float rows want 105 (2 rows), 111 (15), 118 (9) and 124 (2 --
#: ``ground.offset`` and ``shadow.vsm_min_variance``, both four places), so the pin is the table's
#: own ceiling and no row is pinned below what it wants.  Pinned narrower the box stops being one
#: measure again; pinned wider it buys nothing -- the widest string any float row can print is
#: 35 px against a 97 px line edit, and ``-16.000`` at three places (40 px) or five (53 px) still
#: fits with 44 px to spare.
#:
#: The earlier claim that this number copies the colour row's component box is gone with its
#: evidence: ``arp-ui-labels`` pinned 133 as "the shipped colour row's component-box minimum",
#: but that box measured 120 px on its own branch, and after the colour row became a
#: :class:`_VectorField` its component box is :data:`AXIS_FIELD_W` -- 56 px.  There is no 133 px
#: box on this panel to match.  What defect 7 asks for is one right edge for every numeric box, and
#: this panel has it as a property of the layout rather than of this number: the field is right
#: aligned against the reset mark, so its frame ends where the colour and direction frames end --
#: row-local 406, tab 418 at the 420 px panel -- whatever it is pinned to, and the same holds at
#: 473.  Pinning the box to the colour frame's full 185 px would buy the literal "equals the colour
#: box" reading and cost a 158 px line edit for a five-character number, and it would still leave
#: the digits where they are: the float row's digits end at local 384 against the Z column's 390
#: because the spin carries its own arrows, and no width moves that -- only a buttonless field
#: sharing the vector rows' strip would, which is a widget model, not a number.
NUM_FIELD_W = 124
#: The scoped sheets.  ``theme.py``'s ``QAbstractSpinBox { padding: 6px; min-height: 22px }`` is
#: right for a field standing on its own and ruinous for a cell inside a composite: 6 px of
#: padding per side is what makes a 3-place box ask for 144 px and a 22 px band ask for 42.
#: Both numbers are put back on the widget, so the rule dies with the widget and no other panel
#: inherits it -- the sanctioned way to beat a sheet this file does not own.
_CELL_QSS = ("QAbstractSpinBox, QLineEdit { padding: 1px 2px; min-height: 0px;"
             " border: none; background: transparent; }")
_FIELD_QSS = "QAbstractSpinBox, QLineEdit { padding: 1px 2px; min-height: 0px; }"
#: A combo's 36 px is the same arithmetic: ``min-height: 22`` plus ``padding: 6`` per side, and
#: ``setFixedHeight`` cannot beat a style's own minimum -- measured, a bare themed combo stays
#: 36 tall however it is told.  The drop-down's 16 px cell and the painted chevron are untouched,
#: so ``icons`` still draws the arrow out of the rect Qt reserves for it.
_COMBO_QSS = "QComboBox { padding: 1px 4px; min-height: 0px; }"
#: The frame a :class:`_VectorField` draws for itself, in pixels, and the one number its cells'
#: heights are cut by.  It is the app sheet's own ``border: 1px solid`` -- the field has to match
#: the float row's box next to it, or the panel has two weights of outline.
#:
#: It is also the other term of the width invariant at :data:`SPIN_STRIP_W`: the two composites
#: keep splitting one row width into the same thirds only while ``SPIN_STRIP_W + 2 * _FRAME_W``
#: stays equal to :data:`arp_vector.FIELD_INSET` + :data:`arp_vector.STRIP_W`, and the geometry
#: that uses the sum writes it with the named numbers rather than a collapsed ``17`` so the
#: invariant stays readable where it is applied.
_FRAME_W = 1
#: What a vector row's three cells stand for, in order.  Names for the accessible tree only: the
#: panel writes them nowhere on screen, because the position in the field is the label and a
#: component that has to be explained by a hover is a component the row cannot show.
AXIS_NAMES = ("X", "Y", "Z")

#: What a reset mark says when the session has no reset door and the table default is sent
#: as a value instead.  One line, because it lands in the status bar.
NO_DOOR_NOTE = "the session has no arp door yet ({0})"

_params: Optional[Any] = None


def arp_params() -> Any:
    """``atreeviewer.render.advrender.params``, imported at call time.

    Contract section 7: no module under ``ui`` may import ``render`` at module scope, and
    ``tests/test_ui_docks.py`` pins that for the package with a source scan.  A call time
    import is the shape :mod:`.facade` already uses for the channel table, and it keeps
    this file importable on a tree whose render layer is mid build.
    """
    global _params
    if _params is None:
        from atreeviewer.render.advrender import params as module
        _params = module
    return _params


def sections() -> List[Tuple[str, Tuple[str, ...]]]:
    """``[(heading, (group, ...))]`` in table order, algorithms folded into one section.

    The first three groups of ``params.ARP_GROUPS`` are the master switch, the ground
    plane and the lighting, and each of them is a section of the panel on its own.  Every
    group after those is an algorithm, and the panel presents the algorithms as the body of
    one "Render Settings" heading.  Group names come from the owner's constants, so a
    renamed group moves the section instead of orphaning it.
    """
    module = arp_params()
    head = tuple(module.ARP_GROUPS[:3])
    tail = tuple(module.ARP_GROUPS[3:])
    out: List[Tuple[str, Tuple[str, ...]]] = []
    for group in head:
        out.append((str(module.GROUP_TITLES.get(group, group)), (group,)))
    if tail:
        out.append((RENDER_SETTINGS_TITLE, tail))
    return out


#: The last fold state the panel was left in, per block.  A closed tab is *released*, not hidden
#: (ruling 10.42), and the next Tabs menu click builds the panel from the table again -- so without
#: this the fold a person set would die with the widget they never asked to destroy.  Fold state is
#: layout, not a parameter value: the no-QSettings rule (SPEC 8, "never persisted between runs")
#: keeps its force because this dict is process memory, empty at every launch, and because nothing
#: here is a value the session or the renderer can read.  A renamed group title from
#: ``params.GROUP_TITLES`` simply orphans its old entry, which costs one forgotten fold and no lie.
_FOLD_MEMORY: Dict[Tuple[str, ...], bool] = {}


def fold_memory() -> Dict[Tuple[str, ...], bool]:
    """A copy of the remembered fold states, for a test or a snapshot reader."""
    return dict(_FOLD_MEMORY)


def reset_fold_memory() -> None:
    """Forget every remembered fold.  The panel's own tests call it between cases, because a
    shared module dict would otherwise make one case's collapse another case's starting state."""
    _FOLD_MEMORY.clear()


def row_object_name(name: str) -> str:
    """The object name one parameter's row carries, so a test can find it by key."""
    return "arpRow_" + ascii_slug(name)


#: The clause separator an accessible name uses between a control's words and the block it
#: lives in.  :meth:`atreeviewer.ui.arp_sections.SectionHeading._name_for` already joins a
#: heading's facts with commas -- ``"GTAO subsection, expanded, 6 rows"`` -- so the rows read
#: out in the same voice as the headings they hang under.
A11Y_JOIN = ", "

#: The shortest word the echo check counts.  Three is where an effect's own initialism starts
#: (``AO`` names a technique, it does not spell out a heading), and it is the same cut
#: ``tests/test_advrender_shading.section_anchor`` uses; the panel and that guard describe one
#: echo and have to measure it identically.
A11Y_ECHO_MIN = 3


def name_words(text: str) -> list:
    """The lower case alphabetic words of ``text``, dropping anything shorter than three.

    A word list and not a substring test, because "Light Colour" names the "Lighting" section
    through a stem and not through an exact match, and a plain ``in`` would also read
    "Range" as an echo of "Arrange" on some future row.  Accents and digits end a word, which
    keeps "Anti-Aliasing" to ``["anti", "aliasing"]``.
    """
    words: List[str] = []
    run = ""
    for char in str(text).lower():
        if char.isalpha() and char.isascii():
            run += char
        else:
            if len(run) >= A11Y_ECHO_MIN:
                words.append(run)
            run = ""
    if len(run) >= A11Y_ECHO_MIN:
        words.append(run)
    return words


def names_section(label: str, section: str) -> bool:
    """Whether ``label`` already spells out ``section``, in which case the name need not.

    Stem matching in either direction, again exactly like the guard's anchor: "Enable DFAO"
    carries "DFAO" and "Tone Curve" carries "Tone Mapping".  A row that says where it is needs
    no clause repeated after it.
    """
    if not section:
        return False
    label_words = name_words(label)
    for top in name_words(section):
        for word in label_words:
            if word == top or word.startswith(top) or top.startswith(word):
                return True
    return False


def accessible_row_name(label: str, section: str = "", prefix: str = "",
                        qualifier: str = "") -> str:
    """The accessible name of one control of one row: its words, then the block it lives in.

    A sighted person reads ``Power`` under the ``GTAO`` heading and knows which power it means.
    A screen reader is handed the name with no heading around it, so three rows named Power
    arrive as one control read three times -- the defect, which is not a copy problem and is
    not fixed by the heading.  This composes the section into the *name* while
    :data:`ROW_LABEL_W` and ``params.label`` keep the *column* at the one word the owner
    measured it for; :func:`section_anchor`'s ruling in
    :mod:`tests.test_advrender_shading` says the visible half is already right, and nothing
    here contradicts it.

    ``prefix`` is the verb that comes off the same mark ("Reset ", "Pick "), ``qualifier`` the
    word that separates a row's twins -- a float's number box from its slider, one component of
    a vector from the next.  The clause is dropped when the row's own label already says it.
    """
    words = "{0}{1}{2}".format(prefix, label, qualifier)
    if names_section(words, section) or not section:
        return words
    return words + A11Y_JOIN + str(section)


def row_section(heading: str = "", title: str = "") -> str:
    """The block name a row's accessible names carry: its own sub-heading, else its section.

    ``_build_rows`` prints a sub-heading per algorithm group and skips it when the section
    heading already *is* that group's title, so the innermost printed heading is ``title`` for a
    folded row and ``heading`` for the three standalone sections.  Either way it is the words a
    sighted reader has above the row, which is what the name has to hand to a reader who does
    not have them.
    """
    return str(title or heading or "")


# ---------------------------------------------------------------- gate lane
# ``params.gate_reason`` is the whole of what this panel says about a row that cannot do anything
# yet: one sentence, naming the one switch the row is waiting on, put on the row's own name column
# and every control the row owns.  The panel used to add a summary line under the rows for the same
# fact, and a paragraph about forty nine rows is not an answer about the one row a person is holding
# a slider on -- it is a fourth copy of a sentence the row already speaks, priced in the vertical
# pixels the other three routes do not need.  Ruling 10.113 deletes it.  The keys the summary printed
# are not lost: they ride the row as ``arpGate``, they are what :meth:`focus_gate` scrolls to, and
# :meth:`panel_state` publishes them per row.


# ---------------------------------------------------------------- quiet lane
# The gate lane answers "does a pass read this key".  This lane answers what a person holding a
# slider is really asking -- "will the picture change" -- for the cases the gate table cannot see.
# It lives here rather than in ``params.py`` for two reasons: that file's copy is frozen for this
# round, and three of the four cases are not switch states at all, so no gate could carry them.

# It lives here rather than in ``params.py`` because none of the three cases left is a switch state a
# gate could carry: two are facts about the uniform table and about a composition rule, and the third
# is the row's own value sitting on the bound the table declares.  Every verdict is the one sentence
# the row speaks, plus the short form :meth:`_Row.quiet_clause` caches so a write that changed nothing
# is skipped, plus the one switch the sentence blames -- which is what a click on the name column
# jumps to.  There is no summary line under the rows any more (ruling 10.113), so nothing here is
# written for a paragraph; each sentence is written to stand alone on one control.

#: How long one row's quiet sentence may read.  It is the width a row's own sentence is allowed,
#: because the panel speaks one width for everything a row says about itself: what a tool reads
#: through :meth:`AdvancedRenderTab.quiet_reason` and what a person reads in the tooltip are then the
#: same string, and a stand-in entry that runs long cannot make them disagree.
QUIET_REASON_LIMIT = 80

#: A live row a composition rule can discard: ``(key, witness, sentence, clause)``.  The mark prints
#: only while ``witness`` reads true, so a row whose competitor has been switched off stops claiming
#: a swallow it no longer has.  That is still what the lane exists for; it is empty today because the
#: one entry it carried was overtaken by measurement, not because the mechanism was wrong.
#:
#: Its sentence blamed the composite -- ``arp_post.wgsl`` resolves the occlusion as ``clamp(min(gtao,
#: dfao) * contact, 0, 1)`` (SPEC 5.4), and a lane that always loses that min cannot move a pixel --
#: but the composite was never why ``dfao.resolution`` printed an identical frame at 32, 64 and 128
#: voxels.  ``arp_ao.wgsl`` weighted its anchor tap by ``reach * (k2 + n2) / max(k2 + t*t)``, and the
#: march's first tap sits at ``t == near``, so numerator and denominator were the same number and the
#: voxel cancelled itself out exactly; that is also why the row stayed dead with ``gtao.enable`` off.
#: ``750e4cd`` made the kernel credit ``max(voxel, near)**2`` and ``fb833f3`` landed the CPU mirror.
#:
#: Re-measured on tier D with the null proven -- ARP on, the 146-leaf mesh arm (``arm mesh``,
#: ``node_set leaves``, so ``items 146``: under the mesh arm ``node draw all`` selects the same 146
#: leaves, which is a format fact of docs/FORMAT.md and not a truncation), 1280x720 at the fitted
#: ``fill 0.80``, ``material autoload`` reporting ``2 of 2 row(s) bound``, ``taa.jitter 0`` so the
#: state's picture is its own -- the tool's temporal table settles that frame at frame 1 with tail
#: mean 0.0, and the same state in two separate processes lands on one sha256.  There the row moves
#: 11.0432 per cent of texels from 64 to 32 voxels and 10.7106 per cent from 64 to 128, and
#: ``dfao.enable`` 11.1344 per cent (against ``gtao.enable`` 5.1491 and ``contact.enable`` 8.5189).
#: The figures this block used to carry -- 4.6719 per cent for the ladder and 4.5685 for the switch,
#: quoted "at ``items 296``" -- were read before ``_ensure_field`` stopped inflating the volume with
#: ``dfao.range``, on a draw set the mesh arm cannot name, and the commit-message 32/64/128 diffs
#: before them were read off an accumulating frame, where re-setting a key to its own default moved
#: 4.6-5.1 per cent, so neither set evidences anything now.  A panel printing "no pixel yet" about a
#: row that moves nearly twelve per cent of the frame misrepresents the picture worse than one
#: printing nothing.
#:
#: ``ARP_GATES`` still cannot carry such a row: a gate entry means no pass reads the key at all, and a
#: gate meaning "this may lose a min" would stop meaning that.  ``TestQuietRowsSayWhy`` pins the lane's
#: machinery against a stand-in entry and pins this table's emptiness, so re-adding a row is deliberate.
SWALLOWED_ROWS = ()

#: What a row sitting on a bound the table declares says, and the short form cached for the change
#: test.  The bound is written with ``params.format_value``, so the sentence cannot disagree with the
#: reset mark beside it.  The old half was a developer fact rather than the person's one -- that the
#: widget clamps a value past the bound instead of sending it, so ``params.coerce``'s refusal sentence
#: never runs -- and a person who cannot reach ``params.py`` has nothing to do with it.  What they can
#: act on is that the control only moves one way, which is all the sentence says now.
BOUNDED_CEILING_NOTE = "Already at the highest value allowed ({0}), so it can only go down"
BOUNDED_FLOOR_NOTE = "Already at the lowest value allowed ({0}), so it can only go up"
BOUNDED_CEILING_CLAUSE = "at the highest value allowed ({0})"
BOUNDED_FLOOR_CLAUSE = "at the lowest value allowed ({0})"
#: A choice row with one value is a readout wearing a control's shape.
SINGLE_CHOICE_NOTE = "The only value this row can hold is {0}"
SINGLE_CHOICE_CLAUSE = "holds the one value {0}"

#: A key with no slot in ``ArpParams``: the session stores it, ``abi`` packs nothing, and no pass can
#: see it.  Read off ``params.lane_map`` rather than from a second list, so the mark cannot drift from
#: the table it describes.  The sentence says the outcome and not the mechanism -- a person has no way
#: to add a lane to a uniform -- and the greppable key stays where a machine reads it: the
#: ``arpQuiet`` property beside it and every row of :meth:`panel_state`.
NO_LANE_NOTE = "Nothing in the picture reads this value yet"
NO_LANE_CLAUSE = "nothing reads this value yet"


def bound_mark(name: str, spec: Any, value: Any) -> Tuple[str, str]:
    """(``sentence``, ``clause``) for a row with no travel left, or ``("", "")``.

    Two shapes qualify.  A float already on its ceiling or its floor can move in one direction only,
    and the widget hides that by clamping rather than by refusing.  A choice row with a single value
    cannot move at all.  A choice row at the *end* of a longer list is deliberately not marked: the
    list is on screen when the row opens, so the control already says what it can do, and the two
    mode rows that sit first in their list today are there because the tokens are sorted, not
    because anything has run out of travel.
    """
    module = arp_params()
    if spec.kind == module.FLOAT:
        try:
            number = float(value)
        except (TypeError, ValueError):
            return ("", "")
        if number >= float(spec.maximum) - 1e-12:
            shown = module.format_value(name, spec.maximum)
            return (BOUNDED_CEILING_NOTE.format(shown), BOUNDED_CEILING_CLAUSE.format(shown))
        if number <= float(spec.minimum) + 1e-12:
            shown = module.format_value(name, spec.minimum)
            return (BOUNDED_FLOOR_NOTE.format(shown), BOUNDED_FLOOR_CLAUSE.format(shown))
        return ("", "")
    if spec.kind in (module.COUNT, module.MODE) and len(spec.choices) == 1:
        shown = module.format_value(name, spec.choices[0])
        return (SINGLE_CHOICE_NOTE.format(shown), SINGLE_CHOICE_CLAUSE.format(shown))
    return ("", "")


def quiet_mark(name: str, state: Dict[str, Any], spec: Any = None,
               lanes: Any = None, value: Any = None) -> Tuple[str, str, str]:
    """Why a row the gate table calls live still cannot move a pixel, and where to point at it.

    Returns ``(sentence, clause, witness)`` -- all empty for a row that can.  Ordered by how absolute
    the fact is: a key with no lane reaches no pass at all, a swallowed value reaches one and loses
    to its neighbour, and a bounded row can still move, in one direction.  The witness is the switch
    the sentence tells a person to look at; it is empty for the cases that name no switch, which is
    what keeps a click on such a row from jumping them to a row nothing to do with.
    """
    module = arp_params()
    key = str(name)
    lanes = module.lane_map() if lanes is None else lanes
    if key not in lanes:
        return (NO_LANE_NOTE, NO_LANE_CLAUSE, "")
    for entry in SWALLOWED_ROWS:
        if entry[0] == key and module.gate_value(entry[1], state):
            return (entry[2], entry[3], entry[1])
    if value is None:
        value = module.gate_value(key, state)
    spec = spec if spec is not None else module.spec(key)
    sentence, clause = bound_mark(key, spec, value)
    return (sentence, clause, "")


def _single_line(value: Any, limit: int = 200) -> str:
    """Fold anything into one ASCII line fit for a status bar.

    A refusal arrives from ``params`` (already a sentence), from the session (a
    ``CommandError`` that may carry a path and newlines) or from Qt.  The window's own
    :func:`atreeviewer.ui.main_window._one_line` is not importable here without a cycle, so
    the panel washes its own lines: whitespace folded, non-ASCII escaped, tail cut.
    """
    text = " ".join(str(value or "").split())
    if not text:
        return ""
    if not text.isascii():
        text = text.encode("ascii", "backslashreplace").decode("ascii")
    if len(text) > limit:
        text = text[:limit].rstrip() + "..."
    return text


def row_sentence(name: str, spec: Any = None) -> str:
    """The one plain sentence a row says about itself, which is what the panel prints beside it.

    ``params.hint`` is that sentence: one line, inside ``params.HINT_LIMIT``, and written for somebody
    who has never opened the source.  ``params.description`` is not: it is the model's documentation --
    the same text the ``arp`` verb quotes in a refusal and README.md cites -- and forty seven of the
    fifty shipped ones run past eighty characters, the longest past twenty eight hundred.  Reading it
    through :func:`_single_line` cut such a paragraph at 200 characters *mid word* ("...vis.cells are
    writ..."), which is the clipping this door exists to remove: a sentence the table wrote fits, and a
    sentence the panel truncated is a sentence the table never said.

    The panel keeps no second ceiling here.  The UI strings module's ``tip`` is the shipped ceiling
    helper and routing the panel's tooltips through it is another lane's change; this function only
    picks the shorter source, so the two compose instead of colliding.  A row whose table entry has no
    hint falls back to its own label, which is the honest floor: repeating what the row already shows
    beats showing a person a sentence they cannot finish reading.
    """
    spec = spec if spec is not None else arp_params().spec(str(name))
    text = getattr(spec, "hint", None)
    if text is None:
        # A stand-in spec: read the table's own accessor rather than assume the field is on it.
        giver = getattr(arp_params(), "hint", None)
        text = giver(str(name)) if callable(giver) else ""
    text = _single_line(text)
    return text or _single_line(getattr(spec, "label", "") or str(name))


def _marked_tip(reason: str, base: str) -> str:
    """One tooltip: the gate sentence first, then the words the control was built with.

    The separator belongs there only when there is something to separate.  A float row ships its
    sentence on the slider and its spin box carries none, so an inert spin box has to read as the
    reason alone rather than as a reason with a dangling "--" after it.

    The join is :func:`atreeviewer.ui.arp_strings.compose_tip` and not a ``+``, and that is the
    whole of defect 5's remaining half.  Each half already fits the 80 ceiling on its own -- a gate
    sentence runs 36 to 71 characters and a row sentence 45 to 71 -- so neither lane was wrong and
    the ceiling was broken anyway, by concatenating two things that each fit: a built panel handed
    its widgets 94 tooltips over 80, the longest 126, and 137 across the reachable switch states.
    ``compose_tip`` keeps the reason and drops the row sentence whole when the pair cannot fit, so
    the tooltip stays one complete sentence the table wrote instead of becoming a sentence with a
    fragment welded on the end.  A row that is not gated still gets its sentence, which is where a
    description of a working control belongs.

    That is :func:`arp_strings.compose_tip`'s behaviour with the ceiling bolted on, so this is
    the delegation rather than a second implementation: the ceiling holds on the *whole* line,
    not on each half, and the drop order is the ruling's -- the reason keeps every character it
    can because it answers "why did dragging this do nothing", the blurb shrinks first and goes
    entirely before the reason loses a word.  Idempotence comes from the same place, and the
    panel needs it: :meth:`_mark_row` runs again on every write, and a tooltip that lost a word
    to each recompute would erode away during a slider drag.
    """
    return arp_strings.compose_tip(reason, base)


def _decimals(step: float, fallback: int = 3) -> int:
    """Decimal places a spin box needs to show ``step`` without rounding it away."""
    if step <= 0.0:
        return fallback
    for places in range(0, SPIN_PLACES):
        if abs(step * (10 ** places) - round(step * (10 ** places))) < 1e-9:
            return max(places, 0)
    return SPIN_PLACES


def _places_for(value: Any) -> int:
    """Decimal places that show ``value`` back exactly, or the widest a field ever gets."""
    try:
        number = float(value)
    except (TypeError, ValueError):
        return 0
    if number != number or number in (float("inf"), float("-inf")):
        return 0
    for places in range(0, SPIN_PLACES + 1):
        if abs(round(number, places) - number) < 1e-9:
            return places
    return SPIN_PLACES


def _spin_places(spec: Any) -> int:
    """Places a float row needs so every value its own table entry declares survives.

    The step alone is not enough.  ``contact.power`` steps by ``0.1`` but declares the minimum
    ``0.25``, and a field with one decimal shows that ``0.25`` as ``0.3`` -- which is both the
    wrong number on the row and the wrong number a refused edit is rolled back to.  So the step,
    the minimum, the maximum and the default each get a say and the widest one wins.
    """
    want = _decimals(spec.step)
    for value in (spec.minimum, spec.maximum, spec.default):
        want = max(want, _places_for(value))
    return int(max(0, min(SPIN_PLACES, want)))


def _steps_for(low: float, high: float, step: float) -> int:
    """Slider stops for a float range, clamped so a fine ``step`` cannot cost a window."""
    if high <= low:
        return 1
    if step <= 0.0:
        return SLIDER_STOPS
    return max(1, min(SLIDER_STOPS, int(round((high - low) / step))))


class _ARPSlider(QSlider):
    """A float row's slider, which the wheel scrolls past instead of moving (10.53).

    The plain ``QSlider`` this replaces answered a scroll notch with a value change -- one notch
    on ``gtao.radius`` took it from 500 to 503 and accepted the event, so the panel stopped
    scrolling as well.  Twenty eight float rows inside a scroll area is the worst place in the
    application for that default, and the row is the one control here with two editors for one
    parameter, so a notch writes a command through the mirror as well.

    ``StrongFocus`` and not ``WheelFocus`` is the other half of the rule: the extra bit is Qt's
    instruction to move the caret onto the widget when a notch lands on it, which is the hover the
    complaint opened with, and :mod:`.dock_manager` reads the focus to decide which panel a
    ``Ctrl+W`` closes.
    """

    def __init__(self, orientation: Qt.Orientation,
                 parent: Optional[QWidget] = None) -> None:
        QSlider.__init__(self, orientation, parent)
        self.setFocusPolicy(Qt.StrongFocus)
        self.setFixedHeight(ROW_BAND_H)

    def wheelEvent(self, event) -> None:  # noqa: N802 - Qt naming
        event.ignore()


class _ARPField(icons.ThemedDoubleSpinBox):
    """A float row's number field: the themed arrows, inside the row's band.

    :class:`atreeviewer.ui.icons.ThemedDoubleSpinBox` is the only way this panel can show a spin
    arrow at all -- ``QStyleSheetStyle`` does not delegate one, which is the reason that class
    paints a triangle pair from the rects Qt reserved for the buttons -- and routing the field
    through it is what stops the ARP panel's boxes reading differently from the material editor's.

    :data:`_FIELD_QSS` is the part this file owns: the app sheet's ``padding: 6px`` and
    ``min-height: 22px`` make a box ask for 134 px and 42 px, and a row that carries a slider, a
    field and a way back inside 445 px has neither to spare.  The sheet is scoped to the widget, so
    no other panel inherits the measure.
    """

    def __init__(self, low: float, high: float, places: int, step: float,
                 parent: Optional[QWidget] = None) -> None:
        icons.ThemedDoubleSpinBox.__init__(self, parent)
        self.setRange(float(low), float(high))
        self.setDecimals(int(places))
        self.setSingleStep(float(step))
        self.setStyleSheet(_FIELD_QSS)
        self.setFixedWidth(NUM_FIELD_W)
        self.setFixedHeight(ROW_BAND_H)
        self.setFocusPolicy(Qt.StrongFocus)

    def wheelEvent(self, event) -> None:  # noqa: N802 - Qt naming
        event.ignore()


class _ARPCell(QDoubleSpinBox):
    """One component of a vector row: an editor with no chrome of its own.

    The frame, the dividers and the arrows belong to the :class:`_VectorField` that holds the three
    cells, because a row that buys a 15 px arrow column three times cannot show the three numbers
    it is editing.  A cell therefore has no buttons -- and it is a plain ``QDoubleSpinBox`` rather
    than :class:`atreeviewer.ui.icons.ThemedDoubleSpinBox` on purpose, because that class paints its
    triangles from button rects Qt keeps reserving whether or not ``NoButtons`` was asked for, and
    an arrow nobody can click is a lie about a control.

    The axis a cell stands for is not written on it.  ``X ``, ``Y `` and ``Z `` as spin prefixes
    cost 12 px each, made the row's three boxes unequal, and pushed the numbers out of the panel;
    the identity is carried by the position in the field and by :meth:`setAccessibleName`, which is
    where a component name belongs.  Moving it into a tooltip instead would be the abuse of the
    hover 10.113 refuses.
    """

    def __init__(self, low: float, high: float, places: int, step: float,
                 parent: Optional[QWidget] = None) -> None:
        QDoubleSpinBox.__init__(self, parent)
        self.setButtonSymbols(QAbstractSpinBox.ButtonSymbols.NoButtons)
        self.setFrame(False)
        self.setRange(float(low), float(high))
        self.setDecimals(int(places))
        self.setSingleStep(float(step))
        self.setStyleSheet(_CELL_QSS)
        self.setFixedHeight(ROW_BAND_H - 2 * _FRAME_W)
        self.setMinimumWidth(AXIS_FIELD_W)
        # ``Ignored`` horizontally is what lets a cell answer to the field's own measure instead of
        # to Qt's guess at one: a buttonless 3-place box still asks for 71 px because its hint
        # counts the widest text the range can print, and three of those are a row that does not fit.
        self.setSizePolicy(QSizePolicy.Ignored, QSizePolicy.Fixed)
        self.setFocusPolicy(Qt.StrongFocus)

    def minimumSizeHint(self) -> QSize:  # noqa: N802 - Qt naming
        """The cell's real floor, which is the field's measure and not Qt's estimate of one.

        The base class answers from the widest string the range can print plus its own padding and
        button column, and a cell has neither the padding nor the buttons; leaving the guess standing
        would let a caller read a 71 px floor into a 56 px slot and call the row broken.  What a cell
        cannot go below is what :data:`AXIS_FIELD_W` measured -- the widest value the vector lane
        holds, ``-16.000``, at the shipped font, plus the 2 px of padding it keeps.
        """
        return QSize(AXIS_FIELD_W, ROW_BAND_H - 2 * _FRAME_W)

    def wheelEvent(self, event) -> None:  # noqa: N802 - Qt naming
        event.ignore()


class _ARPStepStrip(QWidget):
    """The one arrow column a vector field has, shared by its three cells.

    This is a control and not a picture of one: it steps the cell that holds the focus (the first
    cell when the row has just been clicked and none does), it holds -- one step at once, then a
    400 ms beat, then 60 ms -- the way a spin box button does, and it moves its aim when the pointer
    slides from the upper half to the lower without letting go.  The triangles come from
    :func:`atreeviewer.ui.icons.paint_spin_arrows`, so a strip and a themed spin box cannot drift
    apart in shape, colour, or the 5x4 floor below which ``icons`` leaves a cell blank.
    """

    #: Qt's own button rhythm, the two numbers a spin box holds a pressed arrow to, read out of
    #: :mod:`.arp_vector` so one panel cannot hold two clocks.
    HOLD_MS = arp_vector.STRIP_HOLD_MS
    REPEAT_MS = arp_vector.STRIP_REPEAT_MS

    def __init__(self, field: Any, parent: Optional[QWidget] = None) -> None:
        QWidget.__init__(self, parent)
        self._field = field
        self._up: Optional[bool] = None
        self.setFixedWidth(SPIN_STRIP_W)
        self.setFixedHeight(ROW_BAND_H - 2 * _FRAME_W)
        self.setSizePolicy(QSizePolicy.Fixed, QSizePolicy.Fixed)
        self.setCursor(Qt.PointingHandCursor)
        self._hold = QTimer(self)
        self._hold.setSingleShot(True)
        self._hold.timeout.connect(self._begin_repeat)
        self._repeat = QTimer(self)
        self._repeat.timeout.connect(self._step_now)

    def halves(self) -> Tuple[QRect, QRect]:
        """The two clickable cells, in ``icons``' order: up first, then down."""
        edge = self.height() // 2
        return (QRect(0, 0, self.width(), edge),
                QRect(0, edge, self.width(), self.height() - edge))

    def press(self, up: bool) -> None:
        """One arrow taken: step at once, then repeat on the spin box's own beat."""
        self._up = bool(up)
        self._step_now()
        self._hold.start(self.HOLD_MS)
        self.update()

    def release(self) -> None:
        self._hold.stop()
        self._repeat.stop()
        self._up = None
        self.update()

    def _begin_repeat(self) -> None:
        if self._up is not None:
            self._repeat.start(self.REPEAT_MS)

    def _step_now(self) -> None:
        if self._up is not None:
            self._field.step(self._up)

    def _under(self, event) -> Optional[bool]:
        """Which half the pointer is over, or ``None`` when it is over neither."""
        up, down = self.halves()
        where = event.position().toPoint()
        if up.contains(where):
            return True
        if down.contains(where):
            return False
        return None

    def mousePressEvent(self, event) -> None:  # noqa: N802 - Qt naming
        if event.button() == Qt.LeftButton:
            half = self._under(event)
            self.press(bool(half) if half is not None else True)
            event.accept()
            return
        super().mousePressEvent(event)

    def mouseMoveEvent(self, event) -> None:  # noqa: N802 - Qt naming
        if self._up is None:
            return
        half = self._under(event)
        if half is not None and half != self._up:
            self._up = half
            self.update()
        event.accept()

    def mouseReleaseEvent(self, event) -> None:  # noqa: N802 - Qt naming
        if self._up is not None:
            self.release()
            event.accept()
            return
        super().mouseReleaseEvent(event)

    def paintEvent(self, event) -> None:  # noqa: N802 - Qt naming
        painter = QPainter(self)
        painter.fillRect(self.rect(), QColor(theme.PALETTE["bg_alt"]))
        up, down = self.halves()
        painter.setPen(QColor(theme.PALETTE["border_soft"]))
        painter.drawLine(0, down.top(), self.width(), down.top())
        # A pressed arrow takes the accent, which is the word ``icons`` uses for the arrows of a
        # field that holds the focus; at rest the strip matches the digits it steps.
        ink = (theme.PALETTE["accent"] if self._up is not None else theme.PALETTE["fg"])
        icons.paint_spin_arrows(painter, up, down, ink)
        painter.end()


class _VectorField(QWidget):
    """A colour or a direction as one control: three cells, one frame, one arrow strip.

    This is how the panel solves the row geometry it could not solve any other way.  Three
    independent spin boxes need 3 x 144 px because each pays for a button column and 12 px of
    padding, and the row they live in has 445 px once the name, the picker chip and the way back
    have taken theirs.  Measured on the secondary screen at DPR 1.0, the same three values inside
    one frame cost 185 px: one 15 px arrow column, one 1 px border, cells with 2 px of padding.

    The row stays one line, which is not negotiable, and the field keeps the three editors
    addressable as :attr:`cells`, so every read, write, mirror and colour dialog the panel already
    runs goes through them unchanged.  The frame, the dividers and the active cell are painted here
    rather than styled, for the reason :mod:`.arp_sections` gives for the same choice: a widget that
    owns its ``paintEvent`` is skipped by the app sheet's ``QWidget`` rule, and every sheet this
    file adds is one more rule a future theme can contradict.

    The field places its own cells instead of handing them to a layout, for the one word the row
    geometry turns on: *equal*.  A ``QHBoxLayout`` pays a remainder of one or two pixels to the first
    items it walks, so three boxes that have to read as one control come out 65, 64, 65 -- and change
    which one is short when the dock moves.  Three exact thirds, with whatever does not divide left as
    air between the last cell and the arrows, is the same control at every width.
    """

    def __init__(self, low: float, high: float, places: int, step: float,
                 parent: Optional[QWidget] = None) -> None:
        QWidget.__init__(self, parent)
        self.cells: List[_ARPCell] = []
        for _index in range(3):
            cell = _ARPCell(low, high, places, step, self)
            cell.valueChanged.connect(self._repaint)
            self.cells.append(cell)
        self.strip = _ARPStepStrip(self, self)

    # ------------------------------------------------------------------ state
    def active(self) -> int:
        """Which cell the arrows belong to right now: the focused one, else the first.

        A field nobody has clicked still has to answer a press, and the first component is the one
        a person means when they grab an arrow before choosing.
        """
        for index, cell in enumerate(self.cells):
            if cell.hasFocus():
                return index
        return 0

    def step(self, up: bool) -> None:
        """Step the active cell, taking the caret there first when it is not already."""
        cell = self.cells[self.active()]
        if not cell.hasFocus():
            cell.setFocus(Qt.OtherFocusReason)
        if up:
            cell.stepUp()
        else:
            cell.stepDown()

    def _repaint(self, _value: float = 0.0) -> None:
        self.update()

    # --------------------------------------------------------------- geometry
    def cell_band(self) -> Tuple[int, int]:
        """Where the cells and the arrows sit inside the field: their top edge and their height."""
        height = ROW_BAND_H - 2 * _FRAME_W
        return _FRAME_W + max(0, (self.height() - ROW_BAND_H) // 2), height

    def resizeEvent(self, event) -> None:  # noqa: N802 - Qt naming
        top, height = self.cell_band()
        width = max(0, self.width() - SPIN_STRIP_W - 2 * _FRAME_W) // 3
        edge = _FRAME_W
        for cell in self.cells:
            cell.setGeometry(edge, top, width, height)
            edge += width
        self.strip.setGeometry(self.width() - _FRAME_W - SPIN_STRIP_W, top, SPIN_STRIP_W, height)
        QWidget.resizeEvent(self, event)

    def minimumSizeHint(self) -> QSize:  # noqa: N802 - Qt naming
        return QSize(3 * AXIS_FIELD_W + SPIN_STRIP_W + 2 * _FRAME_W, ROW_BAND_H)

    def sizeHint(self) -> QSize:  # noqa: N802 - Qt naming
        return self.minimumSizeHint()

    # -------------------------------------------------------------- painting
    def paintEvent(self, event) -> None:  # noqa: N802 - Qt naming
        painter = QPainter(self)
        painter.fillRect(self.rect(), QColor(theme.PALETTE["bg"]))
        painter.setPen(QColor(theme.PALETTE["border"]))
        painter.drawRect(self.rect().adjusted(0, 0, -1, -1))
        painter.setPen(QColor(theme.PALETTE["border_soft"]))
        for cell in self.cells[:-1]:
            edge = cell.geometry().right() + 1
            painter.drawLine(edge, _FRAME_W, edge, self.height() - 1 - _FRAME_W)
        for cell in self.cells:
            if not cell.hasFocus():
                continue
            # The accent frame is the field's answer to "which of these three will move", the
            # question a shared arrow strip raises and a box per component never had to ask.
            painter.setPen(QColor(theme.PALETTE["accent"]))
            painter.drawRect(cell.geometry().adjusted(0, 0, -1, -1))
        painter.end()


class _Row(object):
    """One parameter's row: the name, the controls that edit it, and the way back.

    The row keeps no value of its own -- :meth:`AdvancedRenderTab.values` reads it from the
    live widgets every time -- so a control cannot be out of date with itself.  ``guard`` is
    the recursion brake: writing a value into a spin box emits ``valueChanged`` on the way,
    and that route must not be read back as a user edit.
    """

    __slots__ = ("name", "spec", "host", "name_label", "check", "spin", "slider", "combo",
                 "axes", "field", "swatch", "reset", "guard", "inert", "gate", "quiet",
                 "quiet_clause", "witness", "tips")

    def __init__(self, name: str, spec: Any) -> None:
        self.name = name
        self.spec = spec
        self.host: Optional[QWidget] = None
        self.name_label: Optional[QLabel] = None
        self.check: Optional[QCheckBox] = None
        self.spin: Optional[Any] = None
        self.slider: Optional[QSlider] = None
        self.combo: Optional[QComboBox] = None
        self.axes: List[QDoubleSpinBox] = []
        #: The one control a vector row is.  A colour row's is a :class:`_VectorField`; a
        #: direction row's is an :class:`atreeviewer.ui.arp_vector.VectorTriple`, which dev8
        #: fitted the same line with.  Kept because a row has to be able to say what its frame
        #: is -- for a test, for the alignment sweep, and for the collapse that hides it -- and
        #: because the fields are its children: a row that throws this away throws the three
        #: boxes with it.
        self.field: Optional[QWidget] = None
        self.swatch: Optional[QToolButton] = None
        self.reset: Optional[QToolButton] = None
        self.guard = False
        #: The gate sentence for this row, "" when a pass reads it.  Also on the row's widget
        #: as ``property("arpInert")``, which is what ``tools/`` reads.
        self.inert = ""
        #: The key this row is waiting on -- the nearest one, which for several alternatives is
        #: the first the user could turn, not a claim that it is the only way.
        self.gate = ""
        #: The second lane: the sentence for a row every switch in front of it is up for and the
        #: picture still cannot be moved by.  "" when the row can move, and -- unlike ``inert`` --
        #: when it is set the row is NOT dimmed, because nothing here is switched off.  Also on the
        #: row's widget as ``property("arpQuiet")``.
        self.quiet = ""
        #: The quiet sentence's short form, cached so :meth:`AdvancedRenderTab._mark_row`'s change
        #: test can skip a mark whose words did not move; nothing prints it any more.
        self.quiet_clause = ""
        #: The switch the quiet sentence blames, and what a click on a quiet row's name jumps to.
        #: "" for the quiet cases that name no switch (no lane, no travel left).
        self.witness = ""
        #: ``(widget, the tooltip it was built with)`` for every control that carries the mark.
        #: Kept because a row returning to live has to be handed back the table's own sentence
        #: rather than a reconstruction of it.
        self.tips: List[Tuple[Any, str]] = []

    def editors(self) -> List[QWidget]:
        """Every widget whose edit counts as a change to this parameter."""
        out: List[QWidget] = []
        for widget in (self.check, self.spin, self.combo, self.slider):
            if widget is not None:
                out.append(widget)
        out.extend(self.axes)
        return out

    def widgets(self) -> List[QWidget]:
        out = [self.host] if self.host is not None else []
        out.extend(self.editors())
        for widget in (self.field, self.swatch, self.reset):
            if widget is not None:
                out.append(widget)
        return [w for w in out if w is not None]


class _GateNameLabel(QLabel):
    """A row's name, which doubles as the way to the switch that holds the row back.

    The panel never disables an inert control (see
    :meth:`AdvancedRenderTab._refresh_gates` for why), so the mark has to sit where a person is
    already looking and be something they can act on.  The name column is both: it carries the
    colour change, and while the row is inert a click on it asks the panel to point at the gate.
    A row the gate lane calls live and the quiet lane explains is clickable on the same terms --
    :meth:`AdvancedRenderTab.focus_gate` falls back to the switch the quiet sentence blames -- but
    it keeps its colour, because a dim name would say a switch is off.
    A live row hands the press back to ``QLabel``, which keeps the widget the plain label it was
    before any of this existed.
    """

    def __init__(self, tab: "AdvancedRenderTab", name: str, text: str,
                 parent: Optional[QWidget] = None) -> None:
        super().__init__(text, parent)
        self._tab = tab
        self._name = name

    def mousePressEvent(self, event) -> None:  # noqa: N802 - Qt naming
        if event.button() == Qt.LeftButton and (self._tab.is_inert(self._name)
                                                or self._tab.is_quiet(self._name)):
            self._tab.focus_gate(self._name)
            event.accept()
            return
        super().mousePressEvent(event)


class AdvancedRenderTab(QWidget):
    """The Advanced Render parameter panel, driven entirely by ``params.ARP_PARAMS``."""

    #: One refused change, washed to a single ASCII line.  The window shows it in the
    #: status bar, exactly as it does for the material editor's :attr:`error`.
    error = Signal(str)
    #: A change the session took.  The window forwards it to its viewport tab; this panel
    #: never touches a renderer or a canvas (SPEC 8: "the panel itself must not go near the
    #: renderer").
    frames_requested = Signal()

    def __init__(self, controller: Any = None, parent: Optional[QWidget] = None) -> None:
        super().__init__(parent)
        self.setObjectName("advancedRenderTab")
        #: The bridge, kept as a plain Python reference.  :meth:`dispose` drops it, which is
        #: the only reference cycle this widget could take part in.
        self._facade: Any = controller
        self._rows: Dict[str, _Row] = {}
        self._order: List[str] = []
        #: name -> the last value the session confirmed, which is what a refusal rolls back
        #: to.  A refused edit is not remembered as a request; it never happened.
        self._confirmed: Dict[str, Any] = {}
        self._frames = 0
        self._sends = 0
        self._refusals = 0
        self._last_refusal = ""
        self._missing_door = ""
        self._disposed = False
        #: Guards the re-derivation of the width floor against itself: writing a minimum invalidates a
        #: layout, and a layout that has to be re-read must not be re-read from inside its own answer.
        #: See :meth:`eventFilter`.
        self._flooring = False
        self._syncing = False
        #: Counts the commands of this panel's own that are in flight, so the session's echo of
        #: one does not read back as somebody else's write.  See :meth:`_on_session_event`.
        self._applying = 0
        #: The callback handed to the session's listener door, kept so the same object can be
        #: taken back off.  It holds this panel by :class:`weakref.ref` only, which is what
        #: leaves :attr:`_facade` the single reference cycle a live panel takes part in.
        self._listener: Optional[Any] = None
        #: The key :meth:`focus_gate` last pointed at, which is what a test reads instead of asking
        #: Qt which widget holds focus.  The panel writes no sentences of its own under the rows any
        #: more (ruling 10.113), so there is no note text to keep a copy of here.
        self._gate_focus = ""
        #: ``{(heading,) or (heading, title): {"header", "body", "rows", "parent"}}`` for every
        #: foldable block the panel built, in the order the table declares them.  The fold is state
        #: the panel owns -- :meth:`focus_gate` has to open a block before it can put a cursor inside
        #: one -- and the heading widget is only the button.
        self._sections: Dict[Tuple[str, ...], Dict[str, Any]] = {}
        #: ``{key: (section, subsection)}`` for a row, so a jump can walk the blocks behind it.
        self._row_blocks: Dict[str, Tuple[str, ...]] = {}

        root = QVBoxLayout(self)
        root.setContentsMargins(theme.SPACING * 2, theme.SPACING * 2,
                                theme.SPACING * 2, theme.SPACING * 2)
        root.setSpacing(theme.SPACING)

        self.host = QWidget(self)
        self.host.setObjectName("advancedRenderBody")
        body = QVBoxLayout(self.host)
        body.setContentsMargins(0, 0, 0, 0)
        body.setSpacing(theme.SPACING)

        self.scroll = QScrollArea(self)
        self.scroll.setObjectName("advancedRenderScroll")
        self.scroll.setStyleSheet(
            "QScrollArea#advancedRenderScroll { border: none; border-radius: 0; }")
        self.scroll.setWidget(self.host)
        self.scroll.setWidgetResizable(True)
        self.scroll.setFrameShape(QFrame.NoFrame)
        self.scroll.setHorizontalScrollBarPolicy(Qt.ScrollBarAlwaysOff)
        self.scroll.setMinimumHeight(theme.SPACING * 6)

        self._build_rows()
        # Without a tail a folded panel has nothing to spend the viewport's surplus on, so the
        # scroll area hands it to every heading and the sections float apart.  The tail keeps the
        # rows stacked at the top and puts the empty space where an empty space belongs.
        body.addStretch(1)
        root.addWidget(self.scroll, 1)
        # The rows are what make this panel wide, and they only exist from the line above, so the
        # width floor is written here and nowhere earlier.  See :meth:`_apply_row_floor`.
        self._apply_row_floor()
        # ...and that is not the last time it is written.  A heading that folds, a control whose
        # shown value changes and a row that is rebuilt in place all change what these rows demand,
        # and none of them is a show, so the body is asked directly whenever it needs re-laying-out.
        self.host.installEventFilter(self)

        # The table's defaults are the starting display only for a panel with nothing to ask.  A
        # session that answers for its own state is read at once, because a panel mounted over a
        # session that has been driven is showing that session's values from its first paint, not
        # the table's -- and a ``snapshot()`` taken before any paint would otherwise report the
        # defaults while the session, the verb and the renderer all agree on something else.
        self._write_all(arp_params().defaults())
        self._syncing = False
        if controller is not None:
            self._follow_session()
            self.sync_from_session()

    # ------------------------------------------------------------------ build
    def _build_rows(self) -> None:
        """Create one heading per section and one row per parameter, in table order.

        The first three groups get a heading of their own and every algorithm after them is folded
        under one "Render Settings" heading, which is what the panel's four blocks are.  Each heading
        is a :class:`atreeviewer.ui.arp_sections.SectionHeader`, so each one folds: a section hides its
        subsections and their rows, a subsection hides its own rows, and the heading keeps its pitch
        either way.  A section whose heading already *is* the group's title prints no second heading,
        which is why no two lines of this panel ever say the same words.
        """
        module = arp_params()
        for heading, groups in sections():
            self._add_section(heading, groups)
        # A heading prints the count of rows its press takes away, and that number only exists
        # once every row has been recorded -- hence here rather than in :meth:`_add_block`.
        # A section counts everything under it (its subsections' rows included, because closing
        # the section hides those too); a subsection counts only its own rows.
        for block in self._sections.values():
            block["header"].set_count(len(block["rows"]))
        # Nothing is appended after the last row.  A panel is headings and controls, and an
        # explanation of a row belongs to that row: on its name column, on its controls' tooltips, in
        # its accessible description, and on its widget for a tool.  Ruling 10.113.

    def _add_section(self, heading: str, groups: Tuple[str, ...]) -> None:
        """One section heading, the body it folds, and the subsections and rows inside that body.

        The body is a widget with a zero-margin column rather than a framed box, because folding a
        section must cost its rows nothing they already had: the indent, the band and the right edge
        are properties of the row, so a closed section is the same list with the lines taken out and
        not a list that moved sideways.  Nesting is two deep and no further -- a section, then the
        algorithm inside it -- which is the hierarchy ``params.GROUP_TITLES`` actually declares.
        """
        module = arp_params()
        body = self._add_block(heading, self.host.layout(), arp_sections.SECTION_LEVEL)
        for group in groups:
            title = str(module.GROUP_TITLES.get(group, group))
            if title != heading:
                target = self._add_block(title, body.layout(), arp_sections.SUBSECTION_LEVEL,
                                         under=heading)
            else:
                target = body
            for name in module.names_in_group(group):
                self._add_row(module.spec(name), heading=heading, title=title, into=target.layout())

    def _add_block(self, text: str, into: QVBoxLayout, level: str,
                   under: Optional[str] = None) -> QWidget:
        """A heading plus the empty body it folds, appended to ``into``; the body comes back.

        The pair is built here so the fold is wired at the one place that knows both halves.  A
        subsection records its section as its parent, which is what lets a subsection be opened by
        name when the row inside it is the target of a click -- and what stops a section reporting
        itself open while the block above it is shut.
        """
        key = (under, text) if under is not None else (text,)
        header = arp_sections.SectionHeader(text, level, into.parentWidget())
        body = QWidget(into.parentWidget())
        body.setObjectName("arpBody_" + ascii_slug(text, "section"))
        layout = QVBoxLayout(body)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(theme.SPACING)
        into.addWidget(header)
        into.addWidget(body)
        self._sections[key] = {"header": header, "body": body, "rows": [], "parent": under}
        header.toggled.connect(lambda on, which=key: self.set_section_open(which, on))
        # The rebuild case: a panel built after a close comes back the way the person left it.
        # ``set_section_open`` is the one door that moves both halves, and it records nothing new
        # here -- the memory already holds this value, which is where it came from.
        self.set_section_open(key, _FOLD_MEMORY.get(key, True))
        return body

    def _add_row(self, spec: Any, heading: str = "", title: str = "",
                 into: Optional[QVBoxLayout] = None) -> _Row:
        """Build one row out of one ``ArpParam``: name, control set, way back.

        Nothing in here is chosen by hand except the control *shape* for a kind.  The label, the
        sentence, the range, the step, the choices and the default are read from the spec, which is
        what keeps a new parameter from shipping with no words next to it and no reset to fall back
        on.  The sentence is ``spec.hint`` and not ``spec.description``: the description is the
        manual's paragraph -- 47 of the 50 run past 80 characters, the longest past 2800 -- and a
        hover is not where a manual is read.  ``params`` keeps both, and the ``arp <key>`` verb still
        prints the long one.  :func:`row_sentence` is the door that picks it.

        The line is the geometry contract: :data:`ROW_INDENT` of air, a :data:`ROW_LABEL_W` name
        column, the controls, the way back, all inside a :data:`ROW_BAND_H` band.  The label is
        pinned to ``Qt.AlignLeft | Qt.AlignVCenter`` on a band exactly :data:`ROW_BAND_H` tall --
        the row's content box, not the taller :data:`ROW_H` host, so the centred words ride the
        same horizontal line the controls do.  Every row starts on the same x and ends on the same
        x and reads as one column instead of fifty separate widgets.  Alignment is a property of
        this method rather than of each spec, so a row cannot drift out of column by carrying its
        own margin.
        """
        module = arp_params()
        row = _Row(spec.name, spec)
        host = QWidget(self.host)
        host.setObjectName(row_object_name(spec.name))
        host.setProperty("arpGroup", spec.group)
        host.setProperty("arpSection", heading or title)
        host.setFixedHeight(ROW_H)
        layout = QHBoxLayout(host)
        layout.setContentsMargins(ROW_INDENT, ROW_VPAD, 0, ROW_VPAD)
        layout.setSpacing(theme.SPACING // 2)
        row.host = host
        # The block this row's accessible names have to carry.  The visible column keeps
        # ``spec.label`` alone; see :func:`accessible_row_name` for why the two diverge.
        section = row_section(heading, title)

        tip = arp_strings.tip(row_sentence(spec.name, spec))
        # The fallback goes through the same door: a row with no hint still shows its name,
        # and a name is short today only because the label ceiling sits under the tooltip
        # ceiling (10.113 puts the ceiling on every lane that writes a tooltip).
        name_tip = arp_strings.tip(tip or spec.name)
        name_label = _GateNameLabel(self, spec.name, spec.label, host)
        name_label.setFixedWidth(ROW_LABEL_W)
        name_label.setFixedHeight(ROW_BAND_H)
        name_label.setAlignment(Qt.AlignLeft | Qt.AlignVCenter)
        name_label.setToolTip(name_tip)
        # A box layout does not centre an item that overflows its cell: it clamps the item to the
        # cell's top, and widget-level alignment is a no-op once the item is taller than the cell.
        # The name used to carry a :data:`ROW_H` band inside the row's :data:`ROW_BAND_H` content
        # box, so the clamped label sat on the content box's top edge and its centred words landed
        # (ROW_H - ROW_BAND_H) / 2 px below the band every control on the row is built on.  Sizing
        # the label to the content box makes the item fit the cell it is given, so the vertical
        # centring actually happens and the name's text centre rides the same horizontal line the
        # controls do while the column keeps its width and its edge.
        layout.addWidget(name_label)
        row.name_label = name_label
        row.tips.append((name_label, name_tip))

        if spec.kind == module.BOOL:
            # The words live in the name column, so the box carries none of its own: a
            # check box that repeats its row's label is the shape the hygiene sweep in
            # ``tests/test_ui_docks.py`` exists to refuse.
            check = QCheckBox(host)
            check.setAccessibleName(accessible_row_name(spec.label, section))
            check.setToolTip(arp_strings.tip(tip or spec.label))
            check.toggled.connect(lambda _on=False, n=spec.name: self._on_changed(n))
            row.check = check
            layout.addWidget(check, 0, Qt.AlignVCenter)
        elif spec.kind == module.FLOAT:
            spin = self._make_double_spin(spec, host)
            # A float row hands the same number to a slider and to a box, so the two need one
            # word between them or a reader hears "Intensity" twice on one line.  The box is
            # where a value is typed, so it is the "value" of the row.
            spin.setAccessibleName(accessible_row_name(spec.label, section, qualifier=" value"))
            slider = _ARPSlider(Qt.Horizontal, host)
            slider.setRange(0, _steps_for(spec.minimum, spec.maximum, spec.step))
            slider.setAccessibleName(accessible_row_name(spec.label, section))
            slider.setToolTip(arp_strings.tip(tip or "{0} in {1}..{2}".format(
                spec.label, spec.minimum, spec.maximum)))
            row.spin = spin
            row.slider = slider
            layout.addWidget(slider, 1)
            layout.addWidget(spin, 0)
            slider.valueChanged.connect(
                lambda _pos=0, n=spec.name: self._on_slider(n))
            spin.valueChanged.connect(
                lambda _value=0.0, n=spec.name: self._on_changed(n))
        elif spec.kind == module.COUNT:
            combo = self._make_combo(spec, "arpCount_", host, tip)
            for choice in spec.choices:
                # Display text first, item data second: the text is what the row shows and
                # the data is what the panel reads back, so the caps lane can only ever touch
                # the screen (10.113's fifth clause).
                combo.addItem(arp_strings.display_value(spec.name, int(choice)), int(choice))
            combo.setAccessibleName(accessible_row_name(spec.label, section))
            row.combo = combo
            layout.addWidget(combo, 1)
        elif spec.kind == module.MODE:
            combo = self._make_combo(spec, "arpMode_", host, tip)
            for choice in spec.choices:
                # The stored token is the item's data and the caps are its text, which is the pair
                # 10.113 asks for: ``shadow.mode`` has to read ``PCF`` the way its own heading reads
                # ``GTAO``, and the value the session stores has to stay ``pcf``.
                combo.addItem(arp_strings.display_token(str(choice)), str(choice))
            combo.setAccessibleName(accessible_row_name(spec.label, section))
            row.combo = combo
            layout.addWidget(combo, 1)
        elif spec.kind == module.DIRECTION:
            # A direction is edited as numbers because a picker cannot say "point up and
            # slightly back"; ``params`` refuses a zero vector and ``abi`` normalises whatever
            # is left.  The three fields are one :class:`arp_vector.VectorTriple` and not three
            # spin boxes because a row of three components needs one stepper, not three: a
            # buttoned ``QAbstractSpinBox`` cannot be pushed under ~119 px however its sheet is
            # squeezed -- the floor is the style's "seven m's" content assumption, not the
            # digits -- so three of them plus their ``X ``/``Y ``/``Z `` prefixes asked this row
            # for 614 px against a 324 px viewport, the widest demand on the panel.  One shared
            # painted strip over three prefix-less fields is the same control at a fraction of
            # the chrome: still one line, still editable in place, still the table's own range.
            triple = self._make_vector_triple(spec, host)
            triple.setObjectName("arpVector_" + ascii_slug(spec.name))
            row.field = triple
            row.axes = triple.fields()
            # The widget names its own cells by ordinal, which is right for a widget that is not
            # yet in a row.  Here the row knows which axis each cell is and which block it sits
            # in, so the panel overwrites those names with the same composed form its colour rows
            # carry -- ``Direction X, Lighting`` -- and the two vector families read alike to a
            # screen reader.  Nothing painted changes: an accessible name is never drawn.
            for axis, cell in zip(AXIS_NAMES, triple.fields()):
                cell.setAccessibleName(
                    accessible_row_name(spec.label, section, qualifier=" " + axis))
            layout.addWidget(triple, 1)
            # Defect 7's column claim, kept on the triple route: a direction row wears a
            # swatch-width spacer where a colour row's picker chip sits, so every vector field
            # on the panel spans the same x range.
            spacer = QWidget(host)
            spacer.setObjectName("arpSwatchSpacer_" + ascii_slug(spec.name))
            spacer.setFixedSize(SWATCH_PX + 6, ROW_BAND_H)
            layout.insertWidget(1, spacer)
        else:
            # colour: one field holding the three components and the chip that opens the picker.
            # The field is dev7's :class:`_VectorField`, not three prefixed spin boxes, because a
            # buttoned box cannot go under ~119 px and three of them asked every colour row for
            # 606 px against a 324 px viewport -- which is what made a colour row, not the
            # direction, the widest line on the panel.
            low, high, places = 0.0, 1.0, 3
            field = _VectorField(low, high, places, spec.step, host)
            field.setObjectName("arpVector_" + ascii_slug(spec.name))
            field.setToolTip(arp_strings.tip(tip or spec.label))
            for axis, cell in zip(AXIS_NAMES, field.cells):
                cell.setAccessibleName(
                    accessible_row_name(spec.label, section, qualifier=" " + axis))
                cell.setToolTip(arp_strings.tip(tip or spec.label))
                cell.valueChanged.connect(
                    lambda _value=0.0, n=spec.name: self._on_changed(n))
            row.field = field
            row.axes = list(field.cells)
            layout.addWidget(field, 1)
            swatch = QToolButton(host)
            swatch.setObjectName("arpSwatch_" + ascii_slug(spec.name))
            swatch.setAutoRaise(True)
            swatch.setFocusPolicy(Qt.NoFocus)
            swatch.setFixedSize(SWATCH_PX + 6, ROW_BAND_H)
            swatch.setAccessibleName(
                accessible_row_name(spec.label, section, prefix="Pick "))
            swatch.clicked.connect(
                lambda _checked=False, n=spec.name: self._on_pick_color(n))
            row.swatch = swatch
            layout.insertWidget(1, swatch)
        # Every control that can carry a gate sentence keeps the sentence the table wrote for
        # it, collected once here while the base tooltips are the only ones they have.  Read back
        # off the widget rather than re-derived from the spec: what is stored is exactly the
        # string the ceiling allowed, so :meth:`_mark_row` hands it to :func:`_marked_tip` a
        # second time on every recompute and gets the same answer it took the first.
        for widget in row.editors():
            row.tips.append((widget, arp_strings.tip(widget.toolTip())))
        if row.swatch is not None:
            row.tips.append((row.swatch, arp_strings.tip(row.swatch.toolTip())))
        row.reset = self._make_reset(spec, host, section)
        layout.addWidget(row.reset, 0)
        (into or self.host.layout()).addWidget(host)
        self._rows[spec.name] = row
        self._record_blocks(spec.name, heading, title)
        if spec.name not in self._order:
            self._order.append(spec.name)
        return row

    def _record_blocks(self, name: str, heading: str, title: str) -> None:
        """Note which folds a row is behind, and count it against each heading that hides it.

        The count is what a heading prints on its right edge, so it has to be the number of rows a
        press on that heading takes away -- every row for a section, only its own for a subsection.
        """
        keys: List[Tuple[str, ...]] = []
        if heading:
            keys.append((heading,))
            if title and title != heading:
                keys.append((heading, title))
        for key in keys:
            block = self._sections.get(key)
            if block is not None:
                block["rows"].append(name)
        self._row_blocks[name] = tuple(keys)

    def _make_combo(self, spec: Any, prefix: str, parent: QWidget, tip: str) -> QComboBox:
        """A themed dropdown cut to the row's band.

        :func:`atreeviewer.ui.icons.make_combo` is the app's one dropdown -- it paints its own
        arrow because ``QStyleSheetStyle`` hands back none -- and :data:`_COMBO_QSS` is what makes it
        22 px instead of 36: the sheet's ``min-height`` plus 6 px of padding per side is a floor
        ``setFixedHeight`` cannot push through, measured at 36 px tall however the widget is told.
        The drop-down's own 16 px cell is left alone, so the arrow keeps the rect it is drawn from.

        ``tip`` is the row's folded sentence, computed once in :meth:`_add_row`; the label is folded
        behind it rather than set beside it, so a fallback tooltip takes the same ceiling as a real
        one.  The accessible name is not set here either: both callers overwrite it with
        :func:`accessible_row_name` once the items are on and the row knows its block.
        """
        combo = icons.make_combo(parent)
        combo.setObjectName(prefix + ascii_slug(spec.name))
        combo.setStyleSheet(_COMBO_QSS)
        combo.setFixedHeight(ROW_BAND_H)
        combo.setToolTip(arp_strings.tip(tip or spec.label))
        combo.currentIndexChanged.connect(lambda _index=0, n=spec.name: self._on_changed(n))
        return combo

    def _make_double_spin(self, spec: Any, parent: QWidget) -> _ARPField:
        """A number field the wheel cannot turn (the material editor's ``_SpinBox`` rule).

        The rows live in a scroll area, so a notch meant for the list lands on whatever is under the
        pointer; a plain spin box answers that with a step and writes the result to the session.
        Ignoring the event instead of swallowing it hands the notch back to the scroll area, which is
        what it was meant for (CONTRACT.md 10.53).  The places come from :func:`_spin_places`, so the
        field shows the value the table declared rather than a rounded guess at it.
        """
        return _ARPField(spec.minimum, spec.maximum, _spin_places(spec), spec.step, parent)

    def _make_vector_triple(self, spec: Any, parent: QWidget) -> arp_vector.VectorTriple:
        """A direction row's three components as one control with one shared stepper.

        The bound and the decimals are the ones this row has always had: ``params`` gives a
        direction nothing tighter than "finite and typeable", so the panel supplies
        :data:`AXIS_LIMIT` on both sides and three places, which is all a vector ``abi`` is
        going to normalise anyway.  The step stays at ``QDoubleSpinBox``'s own 1.0 rather than
        the table's 0.01, because the shipped row stepped by 1.0 too -- :meth:`_make_double_spin`
        never set one -- and this change is a fit, not a re-tuning of what one press means.

        Each field keeps the row's own write route: ``valueChanged`` runs :meth:`_on_changed`,
        which reads all three back through :attr:`_Row.axes`.  The triple's ``values_changed`` is
        left unconnected on purpose, or every edit would submit twice.
        """
        triple = arp_vector.VectorTriple(parent, low=-AXIS_LIMIT, high=AXIS_LIMIT,
                                         places=3, step=1.0, label=spec.label)
        for field in triple.fields():
            field.valueChanged.connect(
                lambda _value=0.0, n=spec.name: self._on_changed(n))
        return triple

    def _make_reset(self, spec: Any, parent: QWidget, section: str = "") -> QToolButton:
        """The row's way back, named to a screen reader and showing its target in words.

        The tooltip carries the table's own spelling of the default -- ``display_value``, which is
        :func:`params.format_value` with the caps :mod:`.arp_strings` says a token wears on screen --
        rather than a hand-written number, so the promise the mark makes is the promise the table
        keeps and the row keeps the same word for the value twice.

        The name leads with ``Reset`` because that is the handle the sweeps in
        :mod:`tests.test_ui_docks` find a mark by, and it carries the section the same way the
        row's control does: three marks called "Reset Power" are three ways back to three
        different values, and the words "Reset Power" say which none of them.
        """
        button = QToolButton(parent)
        button.setObjectName("arpReset_" + ascii_slug(spec.name))
        button.setIcon(icons.reset_icon(icons.BLACK, (MARK_PX,)))
        # An icon size that equals the drawn edge, so nothing is resampled on the way in.
        button.setIconSize(QSize(MARK_PX, MARK_PX))
        button.setAutoRaise(True)
        button.setFocusPolicy(Qt.NoFocus)
        button.setFixedSize(MARK_PX + 8, ROW_BAND_H)
        button.setAccessibleName(accessible_row_name(spec.label, section, prefix="Reset "))
        # The number is the table's own default rather than a hand-written one, so the promise
        # the mark makes is the promise the table keeps.  "the value the parameter table
        # declares" was the mechanism speaking; a person needs the outcome, which is "default".
        button.setToolTip(arp_strings.tip("{0} back to the default, {1}".format(
            spec.label, arp_strings.display_value(spec.name, spec.default))))
        button.clicked.connect(lambda _checked=False, n=spec.name: self._on_reset(n))
        return button

    # --------------------------------------------------------------- sections
    def section_keys(self) -> List[Tuple[str, ...]]:
        """Every foldable block the panel built, in the order it declared them.

        A section is keyed by its heading and a subsection by the pair, because two groups of the
        table can carry the same title under different sections and a fold has to reach one of them.
        """
        return list(self._sections)

    def section_rows(self, key: Tuple[str, ...]) -> List[str]:
        """The keys one heading hides."""
        block = self._sections.get(tuple(key))
        return list(block["rows"]) if block is not None else []

    def section_is_open(self, key: Tuple[str, ...]) -> bool:
        """Whether one block's rows are on screen -- and, for a subsection, its section's too."""
        block = self._sections.get(tuple(key))
        if block is None:
            return False
        if not block["header"].is_expanded():
            return False
        parent = block.get("parent")
        return True if parent is None else self.section_is_open((parent,))

    def set_section_open(self, key: Tuple[str, ...], on: bool) -> bool:
        """Put one block's rows on or off screen, and keep its heading honest about it.

        :meth:`atreeviewer.ui.arp_sections.SectionHeader.set_expanded` is the quiet door, which is
        what a programmatic fold wants: a panel opening the section a click asked for is not the
        user pressing the heading, and it must not arrive back as a second toggle.  The body is then
        shown or hidden straight from the flag, and the state is recorded in :data:`_FOLD_MEMORY` so
        a panel rebuilt after a close comes back the way it was left.  What comes back is not that
        flag but :meth:`section_is_open`, which reads the header and walks the parent chain: a
        subsection opened while the section above it is shut answers ``False``, because its rows are
        still not on screen no matter how this call left its own body.
        """
        block = self._sections.get(tuple(key))
        if block is None:
            return False
        state = bool(on)
        block["header"].set_expanded(state)
        block["body"].setVisible(state)
        _FOLD_MEMORY[tuple(key)] = state
        return self.section_is_open(key)

    def toggle_section(self, key: Tuple[str, ...]) -> bool:
        """Fold or unfold one block the way a press on its heading would; the new state comes back."""
        block = self._sections.get(tuple(key))
        if block is None:
            return False
        block["header"].toggle()
        return self.section_is_open(key)

    def open_row_blocks(self, name: str) -> bool:
        """Unfold every block ``name``'s row is behind, outermost first.

        This is what makes :meth:`focus_gate` able to promise a cursor the person can see.  Qt does
        not refuse focus to a hidden widget -- measured on 6.11.2, ``setFocus`` on a child of a hidden
        parent returns with ``hasFocus()`` true -- so the failure mode is silent rather than loud: the
        panel would record a jump to a row that is not on screen, and the scroll area has nothing to
        reveal.  Unfolding first is therefore what the *scroll* needs, and :meth:`_focus_landed` is
        what the record needs.
        """
        opened = False
        for key in self._row_blocks.get(str(name), ()):
            if not self.set_section_open(key, True):
                return False
            opened = True
        return opened

    # ---------------------------------------------------------------- readout
    def parameter_names(self) -> List[str]:
        """Every key this panel shows, in table order."""
        return list(self._order)

    def row_widget(self, name: str) -> Optional[QWidget]:
        row = self._rows.get(str(name))
        return row.host if row is not None else None

    def raw_value(self, name: str) -> Any:
        """What the controls say for ``name``, in the shape the widget holds.

        A count reads back as the ``int`` the combo carried as item data, a mode as its
        token, a vector as a three tuple, a bool as a real ``bool``.  Nothing here is
        clamped or guessed: :meth:`values` is where ``params.coerce`` decides whether the
        widgets are expressing a legal value at all.
        """
        module = arp_params()
        row = self._rows.get(str(name))
        if row is None:
            raise ValueError("no arp row for " + str(name))
        spec = row.spec
        if spec.kind == module.BOOL and row.check is not None:
            return bool(row.check.isChecked())
        if spec.kind == module.FLOAT:
            if row.spin is not None:
                return float(row.spin.value())
            return float(spec.default)
        if spec.kind in (module.COUNT, module.MODE) and row.combo is not None:
            data = row.combo.currentData()
            if data is None:
                index = max(0, min(row.combo.currentIndex(), len(spec.choices) - 1))
                return spec.choices[index] if spec.choices else spec.default
            return data
        if spec.is_vector():
            out: List[float] = []
            for spin in row.axes:
                out.append(float(spin.value()))
            return tuple(out)
        return spec.default

    def values(self) -> Dict[str, Any]:
        """Every row's value, coerced through the table's own validator."""
        module = arp_params()
        out: Dict[str, Any] = {}
        for name in self._order:
            out[name] = module.coerce(name, self.raw_value(name))
        return out

    def value_of(self, name: str) -> Any:
        """One coerced row value, or the table default when the row cannot say a legal one."""
        module = arp_params()
        try:
            return module.coerce(name, self.raw_value(name))
        except (ValueError, KeyError):
            return module.default(name)

    def displayed(self) -> Dict[str, str]:
        """``{key: params.format_value(key, value)}`` -- the panel as one ASCII line per row."""
        module = arp_params()
        out: Dict[str, str] = {}
        for name in self._order:
            out[name] = module.format_value(name, self.value_of(name))
        return out

    # ------------------------------------------------------------------ gates
    def gate_state(self) -> Dict[str, Any]:
        """The state the marks are read from: what the rows say right now.

        Not :attr:`_confirmed`, because the rows are what the session last had either taken or
        written back.  After any :meth:`apply`, accepted or refused, the marks and the picture
        describe the same state, so a rollback moves them along with the row instead of needing
        a route of their own, and the panel stays a view of one authority rather than a second
        opinion about it.
        """
        return dict((name, self.value_of(name)) for name in self._order)

    def _refresh_gates(self) -> None:
        """Mark every row no pass reads in this state, and every row a pass reads and discards.

        Two lanes, one walk: the gate lane comes from ``params.gate_reason`` and says which switch is
        holding the row back; the quiet lane comes from :func:`quiet_mark` and says why a row with
        every switch up still reaches no pixel.  A row can carry only one sentence, so a gated row
        never grows a second one.

        Marking is not disabling, and that is a decision taken against the obvious
        implementation.  ``setEnabled(False)`` would be louder, and it would cost three things
        this panel has already committed to: a value could no longer be arranged before the
        switch that reads it is turned on, which is how anyone reaches a state that takes four
        flips to see; the reason would sit inside a widget that cannot be clicked, so the
        sentence would be unreachable exactly when it is needed; and forty nine greyed rows on
        a panel opened for the first time would read as a broken panel rather than an
        unstarted pipeline.  The dim name column is the convention this follows -- the panel states
        an inertness in words and keeps every control usable -- and :meth:`focus_gate` closes
        the gap a disabled widget would have left: the reason names the switch, and a click on
        the row's name puts the cursor on it.

        Every write route ends here, so a parent flipping is enough to move its children: the
        marks come from the table on each pass and never from a copy of the last answer.

        The quiet lane is decided in the same walk rather than a second one, and only for a row the
        gate lane found live.  A gated row already has its answer -- nothing computes it -- and
        stacking a second sentence about what would happen once it computed would be a claim about a
        frame nobody can see.  The order also means one write per mark change: :meth:`_mark_row` skips
        a row whose two lanes both stayed put, and a slider drag must not restyle the panel.
        """
        if self._disposed:
            return
        module = arp_params()
        state = self.gate_state()
        lanes = module.lane_map()
        owners: Dict[str, int] = {}
        for name in self._order:
            row = self._rows[name]
            reason = module.gate_reason(name, state)
            gate = module.primary_gate(name, state)
            key = "" if gate is None else gate.keys[0]
            if reason:
                quiet, clause, witness = ("", "", "")
            else:
                quiet, clause, witness = quiet_mark(name, state, row.spec, lanes)
            self._mark_row(row, reason, key, quiet, clause, witness)
            if key and reason:
                owners[key] = owners.get(key, 0) + 1
        for row in self._rows.values():
            held = owners.get(row.name, 0)
            if row.host is not None and row.host.property("arpGateOwner") != held:
                row.host.setProperty("arpGateOwner", held)

    def _mark_row(self, row: _Row, reason: str, gate: str, quiet: str = "",
                  clause: str = "", witness: str = "") -> None:
        """Put one row's two verdicts on its controls, or take them back off again.

        The sentence reaches the row four ways, because a panel is read four ways: the colour of
        the name column, the first line of each control's tooltip, the accessible description a
        screen reader speaks, and a widget property, which is how ``tools/`` and a test read the
        state without going through Qt's text.  A row whose state did not change is left alone
        entirely: writing a tooltip restyles a widget, and a slider drag would otherwise retint
        every row for each settled value.

        Only the gate lane is allowed to dim the name, and only the gate lane writes ``arpInert``,
        ``arpGate`` and the row's count of dependents: those four are the shipped vocabulary, and a
        reader that counts them must keep counting the same thing.  The quiet lane therefore lands on
        its own property and :meth:`AdvancedRenderTab.is_quiet`, plus the tooltip and the spoken
        description, which a row has to share -- one row, one sentence, gate first.
        """
        if (row.inert == reason and row.gate == gate and row.quiet == quiet
                and row.quiet_clause == clause and row.witness == witness):
            return
        row.inert = reason
        row.gate = gate
        row.quiet = quiet
        row.quiet_clause = clause
        row.witness = witness
        spoken = reason or quiet
        if row.host is not None:
            row.host.setProperty("arpInert", reason)
            row.host.setProperty("arpGate", gate)
            row.host.setProperty("arpQuiet", quiet)
            row.host.setProperty("arpWitness", witness)
        if row.name_label is not None:
            row.name_label.setStyleSheet(
                "QLabel {{ color: {0}; background: transparent; border: none; }}".format(
                    theme.PALETTE["fg_dim"] if reason else theme.PALETTE["fg"]))
            clickable = bool(reason and gate) or bool(quiet and witness)
            row.name_label.setCursor(
                Qt.PointingHandCursor if clickable else Qt.ArrowCursor)
        for widget, base in row.tips:
            widget.setToolTip(_marked_tip(spoken, base))
            widget.setAccessibleDescription(arp_strings.display_sentence(spoken))

    # ------------------------------------------------------- gate readout doors
    def is_inert(self, name: str) -> bool:
        """Whether this panel currently marks ``name`` as having no effect."""
        row = self._rows.get(str(name))
        return bool(row is not None and row.inert)

    def inert_reason(self, name: str) -> str:
        """The sentence the panel shows for ``name``; ``""`` when the row has an effect."""
        row = self._rows.get(str(name))
        return _single_line(row.inert) if row is not None else ""

    def gate_of(self, name: str) -> str:
        """The key ``name`` is waiting on, or ``""``: the gate lane's half of :meth:`jump_key`.

        Deliberately the gate and nothing else, because that is what ``arpGate`` on the row widget
        carries and what the shipped tests read.  A quiet row's target lives on :meth:`witness_of`.
        """
        row = self._rows.get(str(name))
        return str(row.gate) if row is not None else ""

    def inert_rows(self) -> List[str]:
        """Every key the panel marks inert, in table order."""
        return [name for name in self._order if self._rows[name].inert]

    def inert_note(self) -> str:
        """``""`` always: the panel prints no line under its rows (ruling 10.113).

        Kept as a door rather than deleted because ``panel_state()`` publishes the key and a snapshot
        reader parses a shape, not a history.  A row's own answer is :meth:`gate_reason`-shaped and
        lives on the row: :meth:`is_inert`, :meth:`inert_rows`, the ``arpInert`` property, and the
        tooltip of every control the row owns.
        """
        return ""

    # ------------------------------------------------------- quiet readout doors
    def is_quiet(self, name: str) -> bool:
        """Whether ``name`` is live by the gate table and still cannot move the picture.

        Kept apart from :meth:`is_inert` on purpose.  The two words mean different things to a
        caller: an inert row needs a switch moved, a quiet row needs a decision explained, and a tool
        that counts one must not start counting the other.
        """
        row = self._rows.get(str(name))
        return bool(row is not None and row.quiet)

    def quiet_reason(self, name: str) -> str:
        """The sentence the quiet lane shows for ``name``; ``""`` when there is nothing to say."""
        row = self._rows.get(str(name))
        return _single_line(row.quiet, QUIET_REASON_LIMIT) if row is not None else ""

    def witness_of(self, name: str) -> str:
        """The switch a quiet row's sentence blames, or ``""`` when it blames no switch."""
        row = self._rows.get(str(name))
        return str(row.witness) if row is not None else ""

    def quiet_rows(self) -> List[str]:
        """Every key the panel marks quiet, in table order."""
        return [name for name in self._order if self._rows[name].quiet]

    def quiet_note(self) -> str:
        """``""`` always, for the reason :meth:`inert_note` gives.

        The accumulation case used to be stated here once for the whole panel, because which keys the
        temporal resolve averages is a shader fact the table does not carry.  With no line to say it
        on, the panel makes no per row claim about it either -- a wrong per row claim is the
        misrepresentation this lane exists to remove.
        """
        return ""

    def jump_key(self, name: str) -> str:
        """The key a click on ``name``'s name column leads to: its gate first, else its witness.

        One door rather than two call sites, so the row, the cursor and the click cannot disagree
        about where they point.  A gated row is never asked about its witness: the switch that has to
        move is the one the gate sentence already named.
        """
        return self.gate_of(name) or self.witness_of(name)

    def gate_control(self, name: str) -> Optional[QWidget]:
        """The widget a person has to move before ``name`` can do anything.

        The row this finds is the gate's for an inert row and the witness's for a quiet one -- in both
        cases it is the control the sentence on screen just named.
        """
        row = self._rows.get(self.jump_key(name))
        if row is None:
            return None
        editors = row.editors()
        if editors:
            return editors[0]
        return row.host

    def focus_gate(self, name: str) -> str:
        """Scroll to and focus the switch holding ``name`` back; ``""`` when there is none.

        The "point at it" half of contract 10.3's answer.  A key named in a tooltip is only
        useful if the row can be found, so the name column is clickable and this is what a click
        runs: the gate's row is scrolled into view and its control takes focus, which is also how
        a keyboard user reaches the same place.  A quiet row lands on the switch its sentence
        blames, which is why the method covers both lanes: naming a switch in a sentence and
        leaving the person to find it is the same dead end a tooltip without a target is.

        Two things the headings made necessary.  The target's section is opened first, because a
        row can now be behind a fold and Qt will not focus a widget it cannot show.  And the key is
        recorded only once the focus has actually landed, because :attr:`_gate_focus` is the panel's
        claim about where the cursor is -- a claim made before the call, on a row that was hidden,
        was a claim about a cursor that never arrived.  Nothing is emitted and no command is sent:
        this is navigation inside the panel, not an edit of the session.
        """
        key = self.jump_key(name)
        control = self.gate_control(name)
        row = self._rows.get(key)
        if not key or control is None or row is None:
            return ""
        self.open_row_blocks(key)
        try:
            if row.host is not None:
                self.scroll.ensureWidgetVisible(row.host, 0, ROW_H)
            control.setFocus(Qt.OtherFocusReason)
        except RuntimeError:  # pragma: no cover - the C++ side went away first
            return key
        if not self._focus_landed(control):
            return ""
        self._gate_focus = key
        return key

    def _focus_landed(self, control: QWidget) -> bool:
        """Whether Qt took the focus this panel asked for.

        :meth:`QWidget.hasFocus` is the honest answer for a panel on screen and a false one for a
        panel in a window nobody has activated yet -- a test, a scripted launch, a dock restored
        behind another tab.  Qt keeps a focus chain per window and hands the caret out when the
        window becomes active, so the second half of the question is "is this the widget the window
        will focus", which is the same fact read off the window.  A hidden widget fails both halves,
        and that is the case :meth:`open_row_blocks` exists to remove.
        """
        try:
            if control.hasFocus():
                return True
            window = control.window()
            return window is not None and window.focusWidget() is control
        except RuntimeError:  # pragma: no cover - the C++ side went away first
            return False

    def focused_gate(self) -> str:
        """Which key the last :meth:`focus_gate` pointed at; "" until one did."""
        return str(self._gate_focus)

    # ----------------------------------------------------------------- writer
    def _write(self, name: str, value: Any) -> bool:
        """Put ``value`` on the row for ``name``, through the table's coercion.

        Signals are braked while writing: ``setSliderPosition`` and ``setValue`` both emit,
        and an echo of the panel's own write must not read back as an edit.  A value the
        table refuses is not displayed -- the row keeps what it held and the caller hears
        the reason.
        """
        module = arp_params()
        row = self._rows.get(str(name))
        if row is None:
            return False
        try:
            value = module.coerce(name, value)
        except (ValueError, KeyError) as exc:
            self._report("{0}: {1}".format("arp " + str(name), _single_line(exc)))
            return False
        spec = row.spec
        row.guard = True
        try:
            if spec.kind == module.BOOL and row.check is not None:
                row.check.setChecked(bool(value))
            elif spec.kind == module.FLOAT:
                if row.spin is not None:
                    row.spin.setValue(float(value))
                if row.slider is not None:
                    low, high = spec.minimum, spec.maximum
                    span = (high - low) or 1.0
                    row.slider.setValue(int(round(
                        (float(value) - low) / span * row.slider.maximum())))
            elif spec.kind in (module.COUNT, module.MODE) and row.combo is not None:
                index = self._choice_index(spec, value)
                if index >= 0:
                    row.combo.setCurrentIndex(index)
            elif spec.is_vector():
                for spin, component in zip(row.axes, value):
                    spin.setValue(float(component))
        finally:
            row.guard = False
        self._paint_swatch(name, row)
        return True

    @staticmethod
    def _choice_index(spec: Any, value: Any) -> int:
        for index, choice in enumerate(spec.choices):
            if str(choice) == str(value):
                return index
        return -1

    def _write_all(self, state: Dict[str, Any]) -> None:
        """Write every key ``state`` names; keys the panel does not show are ignored."""
        self._syncing = True
        try:
            for name in self._order:
                if name in state:
                    self._write(name, state[name])
        finally:
            self._syncing = False
        self._refresh_gates()

    def _paint_swatch(self, name: str, row: Optional[_Row] = None) -> None:
        """Repaint a colour row's chip from the values its fields hold."""
        row = row if row is not None else self._rows.get(name)
        if row is None or row.swatch is None:
            return
        values = [max(0.0, min(1.0, float(spin.value()))) for spin in row.axes[:3]]
        while len(values) < 3:
            values.append(1.0)
        pixmap = QPixmap(SWATCH_PX, SWATCH_PX)
        color = QColor()
        color.setRgbF(*values)
        pixmap.fill(color)
        row.swatch.setIcon(QIcon(pixmap))

    # ------------------------------------------------------------- session io
    def set_controller(self, controller: Any) -> Any:
        """Re-point the panel at a new session, under the name the window's swap loop calls.

        ``HierarchyOutlineTab``, ``ViewportTab`` and ``MaterialEditorTab`` all expose this door
        and :meth:`MainWindow.set_controller` walks it, so the panel answers to the same verb
        rather than making the window know a fourth spelling.  The reference is plain Python:
        nothing here is parented to, or deleted with, the session.

        The subscription moves with the reference: a panel left watching the session it stopped
        using would re-read rows from a state it no longer reports.
        """
        if controller is not self._facade:
            self._stop_following()
        self._facade = controller
        if controller is not None:
            self._follow_session()
            self.sync_from_session()
        return controller

    def has_door(self, name: str) -> bool:
        """Whether the session answers the named SPEC 7.4 door at all."""
        member = getattr(self._facade, name, None)
        return callable(member)

    def _follow_session(self) -> None:
        """Ask the session to tell this panel when an ARP lane moves.

        The rows are the panel's only copy of the state and the session is the only authority
        for it, so a write made anywhere else -- the ``arp`` verb, a controller member, another
        panel -- has to arrive here as a re-read.  :meth:`showEvent` catches the case where the
        panel was away when it happened; this catches the case where it was on screen, which is
        the one a person watching the picture would call a stale panel.

        Both doors are probed the way the three write doors are, so a session that has no
        listener door simply stays a session the panel re-reads when it is shown.  The callback
        is made once per subscription and kept on :attr:`_listener` because that is the object
        the unsubscription has to hand back, and it closes over a weak reference rather than
        over ``self`` so the subscription cannot be the thing that keeps a released panel alive.
        """
        if self._disposed or self._listener is not None:
            return
        add = getattr(self._facade, DOOR_LISTEN, None)
        if not callable(add):
            return
        hold = weakref.ref(self)

        def on_event(event: Any, payload: Any = None) -> None:
            tab = hold()
            if tab is None:  # pragma: no cover - the panel outlived its session reference
                return
            tab._on_session_event(event, payload)

        try:
            add(on_event)
        except Exception:  # a session that will not be watched is still a session to read
            return
        self._listener = on_event

    def _stop_following(self) -> None:
        """Take the subscription back off, for a re-point or a release."""
        callback = self._listener
        self._listener = None
        if callback is None:
            return
        remove = getattr(self._facade, DOOR_UNLISTEN, None)
        if not callable(remove):
            return
        try:
            remove(callback)
        except Exception:  # pragma: no cover - a door that raises is not a door to depend on
            pass

    def _on_session_event(self, event: Any, payload: Any = None) -> None:
        """One broadcast from the session: re-read the rows when an ARP lane moved elsewhere.

        The echo of this panel's own command is skipped -- :meth:`apply` adopts the reply, which
        carries the same values, and re-reading mid-command would write the rows twice.  Nothing
        here emits :attr:`frames_requested`: a change the panel did not make is not a change the
        panel should ask a frame for, and the count behind :meth:`frames_taken` stays the count
        of this panel's own edits.
        """
        if self._disposed or self._applying or self._syncing:
            return
        if str(event) != ARP_EVENT:
            return
        self.sync_from_session()

    def sync_from_session(self) -> bool:
        """Read the session's ARP state onto the rows, and remember it as confirmed.

        ``False`` means the session had nothing to say -- no door, a refusal, or an empty
        answer -- and the rows keep what they hold.  That is deliberate: an unreadable
        session must not be displayed as "every parameter at its default", which is a
        different claim (contract 10.71).
        """
        if self._disposed:
            return False
        state, note = self._read_state()
        self._missing_door = note
        if not isinstance(state, dict) or not state:
            return False
        module = arp_params()
        known = {name: value for name, value in state.items() if module.is_known(str(name))}
        if not known:
            return False
        self._confirmed.update(known)
        self._write_all(known)
        return True

    def _read_state(self) -> Tuple[Optional[Dict[str, Any]], str]:
        """The session's whole ARP state, with the reason it could not be read.

        A missing door is recorded rather than raised: an empty session, a stub controller
        and dev8's merge that has not landed all look the same from here, and the panel's job
        is to say which of the three it is showing.
        """
        member = getattr(self._facade, DOOR_STATE, None)
        if not callable(member):
            note = NO_DOOR_NOTE.format(DOOR_STATE)
            self._missing_door = note
            return None, note
        try:
            value = member()
        except Exception as exc:  # a session that cannot answer is not a refusal to fix
            return None, _single_line("{0}: {1}: {2}".format(
                DOOR_STATE, type(exc).__name__, exc))
        self._missing_door = ""
        if isinstance(value, dict):
            return value, ""
        return None, "arp_state answered " + type(value).__name__

    def _send(self, name: str, value: Any) -> Tuple[Optional[Dict[str, Any]], str]:
        """Hand one change to the session, and report the reason it was not taken.

        Success is the triple SPEC 7.3 defines for a render option: ``applied`` means a
        live renderer took it, ``pending`` means the session stored it for the next hand
        off.  Anything else -- no door, a raise, an answer that names no value -- is a
        refusal and rolls the row back.
        """
        if not self.has_door(DOOR_SET):
            note = NO_DOOR_NOTE.format(DOOR_SET)
            self._missing_door = note
            return None, note
        member = getattr(self._facade, DOOR_SET)
        self._applying += 1
        try:
            reply = member(name, value)
        except Exception as exc:
            return None, _single_line("{0}: {1}: {2}".format(
                "arp " + str(name), type(exc).__name__, exc))
        finally:
            self._applying -= 1
        self._missing_door = ""
        if not isinstance(reply, dict):
            return None, "arp {0}: the session answered {1}".format(
                name, type(reply).__name__)
        if reply.get("error"):
            return None, _single_line("arp {0}: {1}".format(name, reply.get("error")))
        if reply.get("applied") or reply.get("pending"):
            return reply, ""
        return None, "arp {0}: nothing took the value".format(name)

    def _send_reset(self, name: str) -> Tuple[Optional[Dict[str, Any]], str]:
        """Reset through the session's own door when it has one, else send the default."""
        if self.has_door(DOOR_RESET):
            member = getattr(self._facade, DOOR_RESET)
            self._applying += 1
            try:
                reply = member(name)
            except Exception as exc:
                return None, _single_line("arp reset {0}: {1}: {2}".format(
                    name, type(exc).__name__, exc))
            finally:
                self._applying -= 1
            if isinstance(reply, dict) and (reply.get("applied")
                                            or reply.get("pending")):
                return reply, ""
            if isinstance(reply, dict) and reply.get("error"):
                return None, _single_line("arp reset {0}: {1}".format(
                    name, reply.get("error")))
            if isinstance(reply, dict):
                return None, "arp reset {0}: nothing took the value".format(name)
            return None, "arp reset {0}: answered {1}".format(
                name, type(reply).__name__)
        return self._send(name, arp_params().default(name))

    @staticmethod
    def _reply_value(reply: Optional[Dict[str, Any]], name: str, fallback: Any) -> Any:
        """The value the session says the row holds now, or the one it was given.

        ``state`` is the whole table and ``value`` the single key (SPEC 7.3); either is
        followed before the caller's guess, because the answer *is* the authority.
        """
        if isinstance(reply, dict):
            state = reply.get("state")
            if isinstance(state, dict) and name in state:
                return state[name]
            if "value" in reply and reply["value"] is not None:
                return reply["value"]
        return fallback

    # ------------------------------------------------------------------ edits
    def _on_changed(self, name: str) -> None:
        row = self._rows.get(str(name))
        if row is None or row.guard or self._syncing or self._disposed:
            return
        self.apply(name, self.raw_value(name))

    def _on_slider(self, name: str) -> None:
        """Mirror a slider into its spin box; the spin box is what submits the change.

        Writing one value through two widgets means one route that sends and one that
        displays.  A drag therefore costs one command per settled value, not one per pixel.
        """
        row = self._rows.get(str(name))
        if row is None or row.guard or self._syncing or self._disposed:
            return
        spec = row.spec
        low, high = spec.minimum, spec.maximum
        span = (high - low) or 1.0
        maximum = float(row.slider.maximum()) or 1.0
        value = low + (float(row.slider.value()) / maximum) * span
        row.guard = True
        try:
            if row.spin is not None:
                row.spin.setValue(value)
        finally:
            row.guard = False
        self.apply(name, value)

    def _on_pick_color(self, name: str) -> None:
        """Let the picker own the three fields, then treat it as one edit of one value."""
        row = self._rows.get(str(name))
        if row is None or self._disposed:
            return
        current = QColor()
        values = [max(0.0, min(1.0, float(spin.value()))) for spin in row.axes[:3]]
        while len(values) < 3:
            values.append(1.0)
        current.setRgbF(*values)
        picked = QColorDialog.getColor(current, self, str(row.spec.label))
        if not picked.isValid():
            return
        self.apply(name, (picked.redF(), picked.greenF(), picked.blueF()))

    def _on_reset(self, name: str) -> None:
        """Ask the session for the table's default, through the reset door when it exists."""
        row = self._rows.get(str(name))
        if row is None or self._disposed:
            return
        self._sends += 1
        reply, note = self._send_reset(name)
        if reply is not None:
            value = self._reply_value(reply, name, arp_params().default(name))
            self._confirm(name, value, reply)
            self._frames += 1
            self.frames_requested.emit()
            return
        self._refusals += 1
        self._last_refusal = note
        self.rollback(name)
        self._report(note)

    def apply(self, name: str, value: Any) -> bool:
        """Coerce, send, then adopt the session's answer or roll the row back.

        Returns whether the change reached the session.  This is the method the tests, the
        CLI bridge and any future automation call: a change that never went through it is a
        change the picture does not know about.
        """
        module = arp_params()
        if not isinstance(name, str):
            # ``self._rows.get(str(name))`` used to be the row lookup, so an object that
            # prints a declared key addressed that row and could send through it.  A key is
            # text or there is no row, which is what ``params.spec`` and the controller now
            # say too -- the panel is one of the four surfaces the refusal table pins.
            self._refusals += 1
            self._last_refusal = ("arp keys must be text, got %s"
                                  % type(name).__name__)
            self._report(self._last_refusal)
            return False
        row = self._rows.get(name)
        if row is None or self._disposed:
            return False
        key = name
        try:
            wanted = module.coerce(key, value)
        except ValueError as exc:
            self._refusals += 1
            self._last_refusal = _single_line(exc)
            self.rollback(key)
            self._report(self._last_refusal)
            return False
        if key in self._confirmed and self._same(key, self._confirmed[key], wanted):
            # The row was written back by a sync, or dragged to where it already was.  A
            # second identical command would ask the viewport for a frame that cannot differ.
            self._write(key, self._confirmed[key])
            return False
        self._sends += 1
        reply, note = self._send(key, wanted)
        if reply is None:
            self._refusals += 1
            self._last_refusal = note
            self.rollback(key)
            self._report(note)
            return False
        self._confirm(key, self._reply_value(reply, key, wanted), reply)
        self._frames += 1
        self.frames_requested.emit()
        return True

    def _confirm(self, key: str, value: Any, reply: Optional[Dict[str, Any]] = None) -> None:
        """Remember what the session took, and put exactly that on the row."""
        module = arp_params()
        try:
            stored = module.coerce(key, value)
        except (ValueError, KeyError):
            stored = self.raw_value(key)
        self._confirmed[key] = stored
        self._write(key, stored)
        state = reply.get("state") if isinstance(reply, dict) else None
        if isinstance(state, dict):
            self._confirmed.update(
                {str(k): v for k, v in state.items() if module.is_known(str(k))})
            self._write_all(state)
        else:
            # One row moved and no whole state came back: the marks still have to follow the
            # value that did move, which is the point at which a parent can flip its children.
            self._refresh_gates()

    def _same(self, key: str, left: Any, right: Any) -> bool:
        module = arp_params()
        if module.spec(key).is_vector():
            try:
                return all(abs(float(a) - float(b)) <= module.VECTOR_EPSILON
                           for a, b in zip(module.coerce(key, left),
                                           module.coerce(key, right)))
            except (TypeError, ValueError):
                return False
        return left == right

    def rollback(self, name: str) -> None:
        """Put one row back to the value the session last confirmed."""
        key = str(name)
        fallback = arp_params().default(key) if arp_params().is_known(key) else None
        self._write(key, self._confirmed.get(key, fallback))
        self._refresh_gates()

    def _report(self, message: str) -> None:
        text = _single_line(message)
        if text:
            self.error.emit(text)

    # ---------------------------------------------------------------- width floor
    def row_floor_width(self) -> int:
        """The least width this panel can be shown at without cutting a control off, in pixels.

        The panel is a ``QScrollArea`` with its horizontal bar switched off -- the vertical bar is
        the only one it offers -- so a row that demands more than the viewport paints into does not
        get a bar to reach it with: it is amputated at the panel edge and nothing reports the loss.
        Measured on this tree with the shipped sheet at DPR 1.0, the widest row of the fifty asks
        614 px (``light.dir``) while the whole tab answers ``minimumSizeHint`` 48 px: a scroll area
        reports its own chrome and never what it holds, so the demand is invisible to everything that
        asks the panel how wide it must be -- a dock, a splitter, ``tools/arp_ui_shot.py``.  That
        silence is the reported defect, and CONTRACT.md 10.116 is the ruling that closes it.

        The number is read off the widgets rather than written in here.  It is the body's own
        ``minimumSizeHint`` -- the widest row the panel holds at this moment, and nothing beyond the
        rows, since no note line runs under them any more (ruling 10.113) -- beside what the frame
        and the vertical bar take away from the viewport.
        Writing a literal instead would be wrong twice over: a table row that gets narrower (the
        direction field, a folded section) has to lower the floor with it, and a wider one has to
        raise it, or the panel clips itself again while still believing it promised otherwise.

        The reservation is deliberately one-sided: :data:`Qt.ScrollBarAlwaysOff` on the vertical bar
        would make the bar cost nothing and the floor shrink to the rows alone, and an ``AsNeeded``
        bar over a body far taller than any dock is a bar that *will* appear, so its room is part of
        what the rows need in order to be read.  Being 12 px generous costs slack; being 12 px short
        reproduces the defect.
        """
        try:
            demand = int(self.host.minimumSizeHint().width())
        except Exception:  # pragma: no cover - body torn down mid-teardown
            return 0
        if demand <= 0:
            return 0
        chrome = 0
        try:
            chrome += 2 * max(0, int(self.scroll.frameWidth()))
        except Exception:  # pragma: no cover - area torn down
            pass
        try:
            if self.scroll.verticalScrollBarPolicy() != Qt.ScrollBarAlwaysOff:
                chrome += max(0, int(self.scroll.verticalScrollBar().sizeHint().width()))
        except Exception:  # pragma: no cover - bar policy unreadable
            pass
        return demand + chrome

    def _apply_row_floor(self) -> int:
        """Write :meth:`row_floor_width` as the scroll area's own minimum, and return the figure.

        Set on the area and not on the tab: the area's frame, the room its vertical bar takes and the
        container's margins then add themselves up inside Qt's layout instead of being guessed here,
        which is the only version of this that stays true when the panel is embedded, tabified or
        floated.  A top-level whose layout carries a minimum is *refused* that resize rather than
        given a narrower widget to paint into, and that is the whole mechanism -- the panel stops
        being able to stand in a shape where its own rows are cut.

        Idempotent, because this runs on a show and on a layout request: writing the same number
        again is skipped, so a panel that is shown, hidden and shown again does not ask its container
        for a new size each time.  The move is deliberately *not* one-way, and it cannot be -- a
        figure that only ever grows is the frozen floor this method exists to prevent, so a fold that
        takes rows out of the body hands their room back to the viewport and the unfold asks for it
        again.  :meth:`atreeviewer.ui.dock_manager.DockManager._apply_content_floor` is told which
        case it is looking at by :data:`~atreeviewer.ui.dock_manager.FLOOR_CLAIM`, written here next
        to the number: a claimed minimum is a derived figure an arrangement may move in either
        direction, where an unclaimed one is a pin only its author may move.
        """
        need = self.row_floor_width()
        if need <= 0:
            return 0
        try:
            if int(self.scroll.minimumWidth()) != need:
                self.scroll.setMinimumWidth(need)
            stored = self.scroll.property(FLOOR_CLAIM)
            if stored is None or int(stored) != need:
                self.scroll.setProperty(FLOOR_CLAIM, need)
        except Exception:  # pragma: no cover - area torn down
            return 0
        return need

    def eventFilter(self, obj, event):  # noqa: N802 - Qt naming
        """Re-derive the width floor whenever the panel's own body asks to be laid out again.

        A fold is neither a resize nor a show: the heading hides its body, the body's layout notices,
        and the panel is left standing in a container that still holds the room the rows it just
        stopped showing asked for -- and the same gap the other way round when an unfold brings wider
        rows back with no show event to re-read them.  Every route into either state ends at this one
        Qt event, so a single filter on the body covers the folds, a rebuilt row and any change of
        shape added hereafter, which is why this is a layout hook rather than a call site in each of
        them.

        The layout is activated before the figure is read because a filter runs *ahead* of the default
        handler, and an unactivated layout is one still answering with the old minimums.  Writing a
        minimum invalidates the container's layout rather than the body's, so this read cannot come
        back as a second request of the same filter; :attr:`_flooring` is the cheap belt for that, and
        ``False`` is always returned so Qt still finishes the event it was offered.
        """
        if (obj is self.host and not self._disposed and not self._flooring
                and event.type() == QEvent.LayoutRequest):
            self._flooring = True
            try:
                layout = self.host.layout()
                if layout is not None:
                    layout.activate()
                self._apply_row_floor()
            except Exception:  # pragma: no cover - body torn down mid-request
                pass
            finally:
                self._flooring = False
        return False

    # ---------------------------------------------------------------- lifecycle
    def showEvent(self, event) -> None:  # noqa: N802 - Qt naming
        """Re-read the session whenever the panel comes back on screen.

        A hidden panel emits nothing, so an edit made from the CLI or from another route
        while it was away has to be picked up on the way back in.  The read is one door
        call per show, not a poll, and a session with nothing to say leaves the rows alone.

        The width floor is re-read after that call and not before: the sync writes the session's
        values onto the controls, and a control can wear different words after it than it wore
        before -- a spin box's digits, a combo's item -- which are part of what the panel has to be
        wide enough to paint (:meth:`row_floor_width`).  No line is added or taken away under the
        rows; the floor moves with what the rows themselves are made to show.
        """
        super().showEvent(event)
        if self._disposed:
            return
        self.sync_from_session()
        self._apply_row_floor()
        if self._frames:
            self.frames_requested.emit()

    def panel_state(self) -> Dict[str, Any]:
        """What the window's ``snapshot()`` carries for this panel, with no Qt reads.

        Safe to call after :meth:`dispose` and after the C++ side is gone: it reports the
        shell's Python state, which is the only state a released panel still has.
        """
        return {
            "created": True,
            "disposed": bool(self._disposed),
            "dirty": int(self._frames),
            "sends": int(self._sends),
            "refusals": int(self._refusals),
            "session": "" if not self._missing_door else _single_line(self._missing_door),
            "error": _single_line(self._last_refusal),
            "rows": len(self._rows),
            "values": self.displayed() if not self._disposed else {},
            "inert": [] if self._disposed else self.inert_rows(),
            "inert_note": self.inert_note(),
            "quiet": [] if self._disposed else self.quiet_rows(),
            "quiet_note": self.quiet_note(),
        }

    def frames_taken(self) -> int:
        """How many changes this panel handed to the session, refused ones excluded."""
        return int(self._frames)

    def refused(self) -> int:
        return int(self._refusals)

    def last_refusal(self) -> str:
        return _single_line(self._last_refusal)

    def session_note(self) -> str:
        """Why the panel cannot read the session, or ``""`` when it can."""
        return _single_line(self._missing_door)

    def is_disposed(self) -> bool:
        return self._disposed

    def dispose(self) -> None:
        """Release what the panel holds: the session reference, the signals, every row.

        Reached from :meth:`MainWindow.close_tab` through the shell's release hook, which is
        the only unmount path now that the title bar button hides (ruling 10.42), and from the
        window's own teardown.  Four things go, in this order:

        * the session's ARP subscription is taken back off first, while the facade reference is
          still here to hand the callback to, because a released panel left on a live session's
          listener list would be re-read into rows it no longer owns;
        * every editor's signals are blocked and every outgoing signal of the panel is
          disconnected, so a write made while tearing down cannot arrive as a user edit and a
          deleted window cannot be called back through a stale slot;
        * the row widgets are deleted rather than merely unparented -- the rows are children of
          the scroll body, so releasing that one widget releases all fifty of them, and a
          panel reopened after a close is built from the table again rather than stacked on the
          old set;
        * the session reference is dropped last, because a panel that no longer has a facade
          cannot reach one.

        The Python bookkeeping goes with it, which is what makes a second :meth:`dispose`, a
        second close, or a stray signal after teardown a no-op instead of an error.
        """
        if self._disposed:
            return
        self._disposed = True
        self._syncing = True
        self._stop_following()
        for row in list(self._rows.values()):
            for widget in row.widgets():
                try:
                    widget.blockSignals(True)
                except RuntimeError:  # pragma: no cover - wrapper already delivered
                    continue
        for signal in (self.error, self.frames_requested):
            try:
                signal.disconnect()
            except (RuntimeError, TypeError):  # pragma: no cover - nothing was connected
                pass
        for widget in (self.host, self.scroll):
            try:
                widget.hide()
                widget.setParent(None)
                widget.deleteLater()
            except RuntimeError:  # pragma: no cover - wrapper already delivered
                pass
        self._rows = {}
        self._order = []
        self._sections = {}
        self._row_blocks = {}
        self._confirmed = {}
        self._gate_focus = ""
        self._facade = None
