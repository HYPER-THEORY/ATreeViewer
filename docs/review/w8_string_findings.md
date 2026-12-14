# Round 7 / dev1 -- outward string findings: four report-only items turned into constraints

Provenance. Branch `dev/1-w8` from `main` at `4082ce3`, worktree `worktrees/dev1` of this repository.
Nothing under `atreeviewer/` was written, `tools/outward_freeze.json` was opened read only, and
`tools/_rename.py --gate` still reports the frozen point, which is the acceptance item this round is
built around:

```
gate: outward copy: 1343 strings in 35 files, 60555 characters, fingerprint 2a5bbe44ca8133ce
gate: outward copy matches the frozen point (2a5bbe44ca8133ce), 1343 strings
```

Files this round owns and delivered:

| file | role | state |
| --- | --- | --- |
| `tests/test_model_strings.py` | the machine authority for the outward label sentences (55 cases) | new, committed |
| `docs/review/w8_string_probe.py` | the re-measurement probe, five sections, run on the merged main | committed in the wip checkpoint |
| `docs/review/w8_label_red_demo.py` | the out of band red demonstration, seven mutants | new, committed |
| `docs/review/w8_string_findings.md` | this document | new |

Status of the five brief items, each of which was a report only note in round 6:

| item | round 6 | round 7 | where |
| --- | --- | --- | --- |
| (5) three producers of one label sentence | listed by name, anchors 1312/1387/2536 | counted over the whole product tree, inventory pinned, red proven twice | section 1 |
| (3) "LOD 0 is finest" is voxel only | prose | asserted on hand built ladders, plus a clause draft for dev8 | section 2 |
| (1) `_check_row` prints `0..0` for an empty projection | "cosmetic, needs a ruling" | verdict reached: the template is right, the argument is wrong, and the fix moves no frozen byte | section 3 |
| (2) `_voxel_flat` negative refusal unreachable from a file | "unreachable, unreachable" | reproduced, and the disposition is defence, not dead code | section 4 |
| (4) the 30 byte bound, 22235 labels, the vocabulary and the two patterns | measured at `e11385d` | re-measured at `4082ce3`, every number identical, four anchors moved | section 5 |

---

## 1. Brief item 1: the label sentence, now a census instead of three names

### 1.1 What was asked and what was already there

The brief asks for "your own test file" asserting the three outward label producers are byte
identical, with a red/green demonstration. Before writing it I read the tree, and the tree already
carries `tests/test_refusal_surfaces.py` (dev6, landed) with `LodLabelLockstepTest`, which:

- resolves `atreeviewer/core/model.py:voxel_label`, `atreeviewer/cli/_fallback.py:FallbackResource.representations`
  and `atreeviewer/ui/facade.py:FakeController._voxel_reps` by object,
- reads the literal each body uses, requires one literal per site, and requires the three renders of
  one sentinel to be equal,
- requires each template to still be in dev2's outward copy, and
- has mutation probes that perturb a template in memory to show the comparison can fail.

That is a real gate, and I did not touch it. What it cannot see is the failure class round 6
actually reported: not "these three disagree" but "there might be a fourth place, and nobody has
counted". A site based pin is blind to a producer nobody named, to a module that re-spells the
sentence in a new file, and to a file whose named function stops using the literal while a sibling
helper keeps it. So `tests/test_model_strings.py` takes the opposite subject: the whole tree, counted.

| axis | dev6 `LodLabelLockstepTest` | dev1 `LabelLiteralCensusTest` and friends |
| --- | --- | --- |
| subject | three named callables | every `*.py` under the product tree |
| authority for "these are the producers" | the names in the test | a counted inventory of literals |
| drift by rewording an existing site | red | red |
| drift by adding a fourth producer | green (the new site is invisible) | red |
| drift by removing a producer | red (resolution fails) | red |
| agrees with `tools/outward_freeze.json` | yes, per site | yes, per site and by fingerprint |
| imports the product label path | yes (all three classes) | only `model.py`; facade and fallback are read as text |
| hand built ladder | no | yes, for the LOD scope and the empty range |
| cost, measured | 26 cases, 61 ms of case bodies | 55 cases, 223.6 ms of case bodies (section 6.2: 185 ms of tier wall clock) |

The facade is deliberately read as text rather than imported: the static rules keep Qt inside
`QT_ALLOWED_FILES`, and a census that needs a QApplication to answer a string question is a census
nobody runs on a bare checkout.

### 1.2 The inventory this round counted

From `docs/review/w8_string_probe.py` section 1, run at `4082ce3` with the four shipped bakes visible:

```
  voxel atreeviewer/cli/_fallback.py       :1392  'node %d voxel LOD %d (%.4f)'
  mesh  atreeviewer/cli/_fallback.py       :1404  'node %d mesh (%d tris)'
  voxel atreeviewer/core/model.py          :1326  'node %d voxel LOD %d (%.4f)'
  mesh  atreeviewer/core/model.py          :1331  'node %d mesh (%d tris)'
  voxel atreeviewer/ui/facade.py           :2554  'node {0} voxel LOD {1} ({2:.4f})'

  modules 45, label literals 5 (voxel 3 mesh 2), cost 542 ms
  distinct voxel spellings: ['node %d voxel LOD %d (%.4f)', 'node {0} voxel LOD {1} ({2:.4f})']
  distinct mesh spellings:  ['node %d mesh (%d tris)']
```

"Three producers" is therefore a counted fact at this commit and not a citation of round 6: 45
modules, five literals, two distinct voxel spellings of one sentence, one mesh spelling. The probe
walks every module with the AST; the test module reaches the same five rows by filtering on the two
needles first, which is why its own cold census measures 102 to 177 ms instead of 542 ms.

Symbols behind those five rows: `atreeviewer/core/model.py:voxel_label` (def `:1318`),
`atreeviewer/core/model.py:mesh_label` (def `:1329`),
`atreeviewer/cli/_fallback.py:FallbackResource.representations` (def `:1357`),
`atreeviewer/ui/facade.py:FakeController._voxel_reps` (def `:2509`).

### 1.3 What the new test asserts

55 cases, ten classes, all green on the merged main:

```
Ran 55 tests in 0.225s
OK
tests/test_model_strings.py measured cost
    case bodies, summed (the tier pays this)           223.6 ms
    cold label census (inside the first case)          104.0 ms
    label census                                           5 entries
```

- `LabelLiteralCensusTest` -- the inventory equals `EXPECTED_LABELS` exactly; three voxel producers
  and two mesh producers; one spelling per file per sentence; the facade is the only `{}`-style
  spelling and the only one that is *not* the frozen text byte for byte; the fallback is the core
  sentence verbatim; a fourth producer appearing in a module nobody names changes the count.
- `CanonicalRenderTest` -- the extracted literals, rendered with five operand triples including
  `(101, 7, 0.53125)`, `(3, 0, 1e7)` and `(2 ** 31 - 1, 12345, 123456.75)`, produce identical bytes,
  and identical to what the live producer prints. Each literal must be a string dev2 froze. The
  outward copy is re-hashed with dev2's own algorithm and must still read `2a5bbe44ca8133ce`, with
  1343 strings, 35 files and 60555 characters.
- `LabelPatternAuthorityTest` -- the two `LABEL_PATTERNS` as the shape authority, adversarial
  operands that must match, eleven near miss texts that must not, and the honesty case
  `test_the_pattern_is_padding_tolerant_by_construction`: `node 03 voxel LOD 3 (0.5000)` *does* match
  `^node \d+ voxel LOD \d+ \(\d+\.\d{4}\)$`, so a gate may not read the pattern as a statement about
  how the producer formats an index.
- `VocabularyAuthorityTest` -- `SPACE_LOCAL`, `SPACE_ASSEMBLY`, `KIND_MESH`, `KIND_VOXEL`,
  `REP_KIND_NAMES` read out of the live module; an unreferenced representation row refuses with the
  "space is unknown" sentence instead of naming a fifth word; the kind words are the words the labels
  spell.
- `LodMeaningScopeTest` -- section 2 of this document.
- `EmptyProjectionRangeSentenceTest` -- section 3.
- `NegativeEntryGuardSurfaceTest` -- section 4.
- `RefusalSurfaceTest` -- every sentence this round reasons about has the recorded number of literal
  producers: `row %d out of range 0..%d` once, the negative entry refusal once, the ancestor cycle
  refusal once, `representation index %d out of range 0..%d` four times (two in `model.py`, one in
  `atreeviewer/core/resource.py`, one in `atreeviewer/cli/_fallback.py`), `node index %d out of range 0..%d`
  three times (one in each of the same files). The round 6 hand over counted those two from `model.py`
  alone; the tree count is the one a gate needs.
- `RedGreenDemonstrationTest` -- five in memory mutants, so the pins are shown to be able to fail
  without leaving the process.
- `CostGuardTest` -- cold census under 400 ms, a mutated re-scan under 120 ms, and `tearDownModule`
  prints what the tier pays against a 600 ms allowance for this file. The three bounds are allowances, not
  measurements: the run quoted above paid 104.0 ms and 223.6 ms against them, so the guard is written to
  catch a blow up (an accidental re-scan per case) rather than machine noise.

### 1.4 The red/green demonstration

Two halves, because a pin that has only ever been run against the tree it was written from has not
been shown to constrain anything.

**In suite.** `RedGreenDemonstrationTest` mutates a copy of the module source in memory:

| case | mutation | which pin turns red |
| --- | --- | --- |
| `test_label_case_drift_turns_the_inventory_pin_red` | `voxel LOD %d (%.4f)` to `voxel Lod %d (%.4f)` | the census loses the core producer (the shape no longer matches), so the inventory and the producer count go red |
| `test_precision_drift_turns_the_inventory_pin_red` | `%.4f` to `%.3f` | inventory, and the "is a string dev2 froze" case |
| `test_a_spacing_change_survives_the_shape_and_breaks_the_canonical_pin` | `node %d voxel` to `node %d  voxel` | canonical form, byte render, and the degraded reader agreement. This is the drift a substring or shape filter alone cannot see |
| `test_operand_order_drift_turns_the_render_pin_red` | the call site becomes `(node, lod_error, lod_index)` with the template untouched | only the render comparison. A text equality pin is blind to it |
| `test_removing_a_producer_turns_the_producer_count_pin_red` | the fallback's literal replaced by an unrelated string | producer count and inventory |

**Out of band.** `docs/review/w8_label_red_demo.py` copies `atreeviewer/` to a temporary directory,
edits the copy, and re-runs the tracked module with `ATREEVIEWER_PRODUCT_TREE` pointed at it, so the
assertions come from the repository and the text from the mutant. Seven mutants, all red, baseline
green before and after:

```
baseline (unmutated product tree)
    exit 0, Ran 55 tests in 0.225s OK
one character, LOD to Lod                    exit 1  13 red, incl. LabelLiteralCensusTest.test_product_tree_holds_exactly_the_recorded_labels   VERDICT RED as expected
one precision digit, %.4f to %.2f            exit 1  10 red, incl. LabelLiteralCensusTest                                          VERDICT RED as expected
one space lost inside the sentence            exit 1  10 red, incl. CanonicalRenderTest.test_the_two_spellings_of_the_voxel_sentence_are_the_same_sentence   VERDICT RED as expected
degraded reader gets its own wording          exit 1   6 red, incl. CanonicalRenderTest.test_the_degraded_reader_still_agrees_with_the_core      VERDICT RED as expected
mesh row learns an LOD number                 exit 1   9 red, incl. LabelLiteralCensusTest                                          VERDICT RED as expected
the bound clamps at zero instead of the count exit 1   2 red, both RefusalSurfaceTest                                                VERDICT RED as expected
a fourth producer appears in a module nobody names exit 1 6 red, incl. LabelLiteralCensusTest                                        VERDICT RED as expected
after the mutants, the tracked tree again     exit 0, Ran 55 tests in 0.252s OK
every mutation turned the tracked suite red, and the unmutated tree is green
```

The script exits non zero if a mutant leaves the suite green, and non zero if a mutant goes red only
somewhere unexpected, so it is a gate as well as a demonstration. Two mutants also produce an ERROR
rather than a FAIL, and that is the honest reading: `test_each_producer_literal_is_a_string_dev2_froze`
raises `KeyError` when the census names a file the outward copy does not have, and
`test_the_kind_words_are_the_words_the_labels_spell` raises `IndexError` when the mesh literal it
reads has become arity three. An error is a red; it is not a pass.

### 1.5 The collision, stated plainly

Brief items 1, 3 and 4 name work dev6 landed in `tests/test_refusal_surfaces.py` and
`docs/review/w6_refusal_surfaces.md`: the three producers, the empty projection sentence and the
negative entry guard. I did not edit that file, did not rename anything in it, and did not duplicate
its three pins in mine except where a whole tree count needs the same facts to be reachable from a
different subject. The two modules fail for different reasons, so a future round that wants one label
gate should keep the census and may then fold dev6's lockstep into it; that is dev5's and dev6's call,
not mine.

---

## 2. Brief item 2: "LOD 0 is the finest" is a voxel-only claim, now machine asserted

### 2.1 The claim, and the row that defeats the unscoped version

`atreeviewer/core/model.py:HierarchyIndex.representations` (def `:689`) walks the stored span, so the
LOD number in a label is the *stored position*, and appends the node's mesh row last with
`lod_error` exactly `0.0`. A mesh is exact, so its error is the minimum of the ladder, and the mesh
row is the last element, not the finest rung. Any statement of the form "the row with the least error
is LOD 0", read across the whole returned list, is therefore false on a legal tree. Round 6 said this
in prose. It is now asserted on hand built tables, so the assertion survives an absent asset:

```
LodMeaningScopeTest
  test_inside_the_voxel_rows_lod_zero_is_the_least_error
  test_across_the_whole_ladder_the_mesh_row_is_the_least_error
  test_the_lod_number_is_a_stored_position_not_an_error_rank
  test_the_number_separates_rows_whose_error_text_is_identical
  test_a_reversed_span_still_prints_lod_zero_first
  test_the_single_level_corner
  test_a_voxel_only_ladder_has_no_mesh_row_to_confuse_the_rule
  test_the_error_field_is_the_stored_float_not_the_input
```

The second case is the scope itself: with a span of `0.05, 0.25, 0.5` plus a mesh row, the minimum of
the whole ladder is the mesh row and the minimum of the voxel rows is LOD 0. The fourth case is the
tie rule the shipped data needs (section 5.3: 94 tied spans in A, 1 in B): two rows can print the same
error text, and only the LOD number separates them, so the number is load bearing for label identity
and a gate may not key on the error field. The fifth case states where the ordering claim really lives:
a span deliberately stored coarse to fine still prints `LOD 0` for its coarsest row, because the label
only reports position. `atreeviewer/core/container.py:validate_tree` (def `:612`, refusal `:766`) and
its oracle mirror `atreeviewer/cli/_fallback.py:_check_voxel_spans` (def `:1062`, refusal `:1108`) are
what make fine first a property of an accepted file.

### 2.2 Clause draft for dev8 (a draft; `docs/CONTRACT.md` was not edited)

The contract already freezes the ordering itself, so the draft below adds only the label half. Sections
`docs/CONTRACT.md` 10.79 (stored order is the returned order, mesh last, the list is not monotonic),
10.80 (extremes are named by value over **voxel** representations, tie broken by the smallest LOD index)
and 10.82 (a decreasing span is refused, a tie is not) are cited rather than restated, and this clause
is written to sit after 10.91.

```markdown
## 10.92 A label's LOD number is a stored position, so the finest level claim is scoped to voxel rows

**The symptom.**  Three rounds of prose said "LOD 0 is the finest" and meant three different
subjects: the file's stored order (10.79), the extremum a caller may select (10.80), and the text
`voxel_label` prints. Only the first two were ruled on. A reader who takes the sentence as the
subject reads the label of every ladder, sees the mesh row's `(0.0000)`, and concludes the mesh is
LOD 0. The text never said that; the mesh label carries no LOD number at all, and the mesh row is
appended after the last voxel row.

**The decision.**

- The number in `node %d voxel LOD %d (%.4f)` is the stored position of that row inside the node's
  voxel span, zero based. It is not an error rank, not a `representation_index`, and not a level
  count. A tie in `lod_error` therefore does not merge two labels: the number separates them.
- The ordering sentence "LOD 0 is the finest" is a claim about the **voxel rows of an accepted
  file**, and it is carried by the refusal in 10.82, not by the label text. A label states position;
  the container states direction.
- No consumer may read the end of a representation list as an extremum: the mesh row is last and
  its `lod_error` is the placeholder `0.0`, the minimum of every ladder. 10.80 already forbids the
  selection, this forbids inferring it from order.
- The label sentence is outward copy. One text, three producers
  (`atreeviewer/core/model.py:voxel_label`, `atreeviewer/cli/_fallback.py:FallbackResource.representations`,
  `atreeviewer/ui/facade.py:FakeController._voxel_reps`), and a census of the product tree rather
  than a list of names decides what "three" means, because a fourth spelling is drift the named
  comparison cannot see.

**Evidence, landed.**  `tests/test_model_strings.py` `LabelLiteralCensusTest` (the inventory),
`LodMeaningScopeTest` (the scope, on hand built ladders) and `RedGreenDemonstrationTest` (the pins
can fail); `tests/test_refusal_surfaces.py` `LodLabelLockstepTest` (the three named producers);
`docs/review/w8_string_probe.py` section 2 (the 22235 labels of the shipped bakes, 0 regex misses,
0 duplicate labels, 0 ladders contrary to LOD 0 finest inside the voxel rows, mesh row 0.0 and last
in every one of 2732 multi row ladders).
```

Two numbers in that draft are dev1 measurements this round rather than restatements: `2732` is A's
1181 plus B's 787 plus C's 618 plus D's 146 multi row ladders, and the `0` counts come from the probe
run in section 5.

---

## 3. Brief item 3: `_check_row` on an empty projection -- verdict, diff draft, freeze impact

### 3.1 The verdict

The sentence is `row %d out of range 0..%d`, produced by
`atreeviewer/core/model.py:HierarchyProjection._check_row` (def `:1285`, raise `:1296`):

```python
raise AtreeFormatError(
    "row %d out of range 0..%d" % (index, max(0, self.row_count - 1))
)
```

**The template is correct. The argument is wrong.** `0..N` is the inclusive admissible range, which is
exactly what a projection with rows means, and what a projection with no rows cannot mean. The
`max(0, ...)` clamp turns "there is no admissible row" into "row 0 is admissible", so an empty
projection refuses row 3 by naming a row it then refuses itself:

```
row 3 out of range 0..0        # says row 0 exists
row 0 out of range 0..0        # and refuses row 0
```

Both lines are what `tests/test_model_strings.py:EmptyProjectionRangeSentenceTest` measures; the pair
is the defect stated as an observation instead of an opinion. The refusal is right, the arity is right,
the sentence is one line of ASCII, and only the clamped bound is wrong.

The decisive fact is that this product already spells an empty range the other way. Every sibling range
refusal passes `count - 1` with no clamp: `atreeviewer/core/model.py:space_name` (def `:636`) and its two
mirrors `atreeviewer/core/resource.py` `:379` and `atreeviewer/cli/_fallback.py` `:1262` print the
representation form, and `atreeviewer/core/model.py:node_voxel_representations` `:671`,
`atreeviewer/core/resource.py:_check_node` `:322`, `atreeviewer/cli/_fallback.py:_check_node` `:1249`
print the node form the same way.
Measured through the hand built path in
`test_the_product_already_prints_an_empty_range_unclamped_elsewhere`: an index whose representation table
is empty refuses with

```
representation index 3 out of range 0..-1
```

So `0..-1` is not a new outward spelling this round would introduce; it is the shipped one, and
`_check_row` is the only range refusal under `atreeviewer/` that clamps. Round 6 called this
"cosmetic"; it is cosmetic in effect and *inconsistent* in kind, and the inconsistency is the part worth
fixing.

### 3.2 The diff drafts, and what each one costs the outward copy

Nothing was applied. `atreeviewer/core/model.py` is read only for this round, and
`tools/outward_freeze.json` was never opened for writing. The impacts below are computed by
`docs/review/w8_string_probe.py` section 4, which re-implements dev2's digest exactly
(`sha256` over each literal body plus one `NUL`, then `sha256` over the sorted `path TAB digest`
lines, first 16 hex characters) and first proves it agrees with the stored document:

```
  baseline recomputed here: fingerprint 2a5bbe44ca8133ce, strings 1343, characters 60555
  baseline as stored:       fingerprint 2a5bbe44ca8133ce, strings 1343, characters 60555
  recomputation matches the stored document: True
```

**Draft A -- change the argument, keep the literal. Recommended.**

```diff
--- a/atreeviewer/core/model.py
+++ b/atreeviewer/core/model.py
@@ class HierarchyProjection:_check_row
             raise AtreeFormatError(
-                "row %d out of range 0..%d" % (index, max(0, self.row_count - 1))
+                "row %d out of range 0..%d" % (index, self.row_count - 1)
             )
```

Outward copy impact: **none**. The frozen unit is the literal, and entry 42 of
`atreeviewer/core/model.py` in `tools/outward_freeze.json` keeps the byte text `row %d out of range 0..%d`,
so strings stay 1343, characters stay 60555 and the fingerprint stays `2a5bbe44ca8133ce`. dev2 needs no
regeneration run. This is also the only draft that fixes the *class* of defect rather than one instance:
it makes the fifth range refusal agree with the other four.

Behaviour impact: an empty projection reads `row 3 out of range 0..-1`, and `row 0 out of range 0..-1`.
A non-empty projection is untouched, because `row_count - 1` is already non negative there. Nothing in
`atreeviewer/` parses this text (grepping the tree for `out of range 0..` finds only the four producers
above plus the `num_tex_coords` and `material index` families), and no CLI envelope field carries it.

Pins that flip, and their owners:

| file | line | what it pins | who must change it |
| --- | --- | --- | --- |
| `tests/test_refusal_surfaces.py` | `:432` | `row %d out of range 0..0` on an empty projection | dev6 (dev5 owns the file) |
| `tests/test_refusal_surfaces.py` | `:439` | the same through `rep_kind_name` | dev6 (dev5 owns the file) |
| `tests/test_model_strings.py` | `test_the_sentence_promises_a_range_the_empty_projection_does_not_have` | the current bound, and that row 0 is refused | dev1, i.e. me, on approval |
| `tests/test_model_strings.py` | `test_every_public_row_argument_answers_the_same_sentence` | the same sentence from four public paths | dev1, on approval |
| `docs/review/w6_refusal_surfaces.md` | section 2 | the recommendation to accept as is | dev8 |

I am not editing `tests/test_refusal_surfaces.py`: it is another member's file and the change is a
product decision. On approval I will update the two cases in my own module in the same commit as the
product change, and hand dev6 the one line they need.

**Drafts B, C and D -- change the literal.** Each keeps the meaning and moves the frozen point. All
three are two operand or three operand renders of the same fact, and all three were computed against
entry 42, which is 25 characters long today:

| draft | literal | chars | delta | strings | fingerprint |
| --- | --- | --- | --- | --- | --- |
| A keep literal, honest bound | `row %d out of range 0..%d` | 25 | 0 | 1343 | `2a5bbe44ca8133ce` unchanged |
| B count instead of range | `row %d is outside this projection, which holds %d rows` | 54 | +29 | 1343 | `7e6a4066eb992ba6` |
| C range with the count named | `row %d out of range 0..%d of %d rows` | 36 | +11 | 1343 | `a2d41cce016bf30f` |
| D empty aware single sentence | `row %d out of range, the projection holds %d rows` | 49 | +24 | 1343 | `db0386e29abb8bcd` |

Notes the leader needs to rule on B, C or D:

- the string count does not move (1343 either way), only the character total and the digest; a
  reword is a `tools/_rename.py --freeze --write` regeneration plus a new frozen point in
  `docs/CONTRACT.md` 10.90's table, i.e. two owners' files,
- C is the only candidate that needs a **third operand**, so it changes the raise statement and not
  just the string; `tests/test_model_strings.py` asserts the arity of each candidate in
  `test_the_reword_candidates_and_the_arity_each_one_needs` precisely so this is not discovered later,
- my module's `RefusalSurfaceTest.test_the_row_range_sentence_is_not_widened_into_a_second_shape`
  currently requires B, C and D to be absent from the tree. Adopting one makes that case red on
  purpose: it is the drift detector, and the fix is to move the adopted candidate into the recorded
  inventory. The red demo proves it does go red.

Recommendation: **A**. It is free on the freeze, it removes an inconsistency instead of adding words,
and it keeps the outward sentence dev2 froze and the pixel baseline recorded against it.

---

## 4. Brief item 4: the negative entry refusal is defence, not dead code

### 4.1 What was asked

Round 6 reported `atreeviewer/core/model.py:_voxel_flat` (def `:877`, refusal `:899`) as unreachable
from a shipped asset: the container's `voxel_index_offset` column is unsigned, and the projection
casts the span to `int64`, so no file can hand it a negative entry. The brief asks for falsifiable
evidence -- what actually happens if a negative is passed -- and a judgement.

### 4.2 The evidence, driven for real

`docs/review/w8_string_probe.py` section 5, and the same drives in
`tests/test_model_strings.py:NegativeEntryGuardSurfaceTest`:

```
  node table column dtypes the projection is built from: voxel_index_offset uint32, voxel_index_count uint32
  hand built int64 holding -1                -> AtreeFormatError: voxel representation index array holds a negative entry
  hand built int8 holding -1                 -> AtreeFormatError: voxel representation index array holds a negative entry
  hand built float64 holding -1.0            -> AtreeFormatError: voxel representation index array holds a negative entry
  plain Python list holding -1               -> AtreeFormatError: voxel representation index array holds a negative entry
  uint32 holding 0xFFFFFFFF (no negative)    -> AtreeFormatError: voxel representation index array names representation 4294967295, past the representation table of 1 rows
  uint32 holding 0 (in range)                -> accepted, row_count 1
  tier A: dtype uint32, min 1, max 1235, negatives 0
  tier B: dtype uint32, min 1, max 841, negatives 0
  tier C: dtype uint32, min 1, max 636, negatives 0
  tier D: dtype uint32, min 1, max 164, negatives 0
```

Reading of the six drives: a negative entry reaches the guard through the public constructor and is
refused by that sentence, whatever signed spelling it arrives as (`int8`, `int32`, `int64`, `float64`
and a plain Python list all arrive as int64 negatives, because the cast is what the guard looks at).
An unsigned `0xFFFFFFFF`, which is what a corrupt file *can* produce, is not refused by the guard: it
survives the cast as 4294967295 and is refused one stage later by the range sentence that names the
value, the row it was supposed to reach and the table size. And on all four shipped bakes the column is
`uint32` with no negative, exactly as round 6 claimed.

### 4.3 Judgement

**Defence, keep it.** Three reasons, in the order I weigh them:

1. `HierarchyProjection.__init__` (def `:807`) is a public constructor whose third argument is the span
   array, and `atreeviewer/core/model.py:HierarchyIndex` takes the same array. Every shipped asset path
   gives it `uint32`, so the guard cannot fire there, but a caller that builds a projection from its own
   tables -- a test fixture, a converter, a future reader that keeps an int32 index column -- is the
   addressee, and the sentence names the array rather than the caller.
2. It is not unreachable code, it is an unexercised branch of a public signature. Deleting it would
   replace a one line refusal with the next stage's nonsense: a negative offset into a numpy gather
   either wraps into a huge index and trips the range sentence naming a representation id the caller
   never wrote, or reads a wrong row silently.
3. Its cost is one comparison over the span, on the load path that already allocates the cast.

What is true and worth carrying forward is narrower than "unreachable": **no fault injection corpus can
reach it through the container**, because the container's column is unsigned. dev5 and dev8 should
cover it the way `tests/test_model_strings.py` and dev6's `NegativeVoxelEntryGuardTest` do -- by
constructing the projection directly -- and a gate that demands asset driven coverage of this branch is
asking for a case that cannot exist.

---

## 5. Brief item 5: the numbers re-measured on the merged main

Same probe, same commit as the delivered code, `ATREEVIEWER_ASSETS` pointed at the four shipped bakes.
The point of re-running is that round 6's numbers were taken on a tree that had not yet absorbed dev3's
facade fix, dev6's tests and dev8's contract sections.

### 5.1 The sweep

| tier | asset | nodes | labels | voxel rows | mesh rows | LOD numbers | rows per LOD | regex misses | duplicate labels | longest label |
| --- | --- | --- | --- | --- | --- | --- | --- | --- | --- | --- |
| A | `Tree_Yoshino_Cherry_01_A.atree` | 2361 | 10069 | 8888 | 1181 | 0..8 | 0:2361 1:1181 2:1181 3:1181 4:1181 5:930 6:421 7:358 8:94 | 0 | 0 | 30 B |
| B | `Tree_Yoshino_Cherry_01_B.atree` | 1573 | 6443 | 5656 | 787 | 0..8 | 0:1573 1:787 2:787 3:787 4:787 5:587 6:174 7:173 8:1 | 0 | 0 | 30 B |
| C | `Tree_Yoshino_Cherry_01_C.atree` | 1235 | 4657 | 4039 | 618 | 0..5 | 0:1235 1:618 2:618 3:618 4:618 5:332 | 0 | 0 | 30 B |
| D | `Tree_Yoshino_Cherry_01_D.atree` | 291 | 1066 | 920 | 146 | 0..5 | 0:291 1:146 2:146 3:146 4:146 5:45 | 0 | 0 | 29 B |

Totals: 5460 nodes, 22235 labels, longest label 30 bytes, i.e. `LABEL_BYTE_BOUND_ON_SHIPPED_BAKES = 30`
holds at `4082ce3` exactly as it did at `e11385d`. The 30 bytes is reached by A, B and C and missed only
by D, whose largest node index is three digits, which is the whole explanation of the bound: it is
`"node %d voxel LOD %d (%.4f)"` with a four digit node id.

### 5.2 The claims about the text

| claim | measured |
| --- | --- |
| labels the two patterns do not match | 0 of 22235 |
| duplicate labels inside a tier | 0 in A, B, C, D |
| ladders whose LOD 0 voxel row is not the least error | 0 in A, B, C, D |
| spans whose `lod_error` decreases anywhere | 0 in A, B, C, D |
| mesh rows whose `lod_error` is not exactly 0.0 | 0 of 2732 |
| mesh rows that are not the last row of their ladder | 0 of 2732 |
| coarse end ties (two rows print the same error text) | A 94, B 1, C 0, D 0 |
| the LOD number is width limited | no: `voxel_label(3, 10, 0.5)` is `node 3 voxel LOD 10 (0.5000)` |
| the error field is width limited | no: `voxel_label(3, 0, 1e7)` is `node 3 voxel LOD 0 (10000000.0000)` |

The two `1e7`/`LOD 10` rows are why `LABEL_PATTERNS` uses `\d+\.\d{4}` rather than a fixed width: a
freeze gate with a five character float field would not match a legal label. `tests/test_model_strings.py`
carries both renders as operands, not as prose.

### 5.3 The vocabulary, read out of the live module at this commit

```
  SPACE_LOCAL      = 'local'
  SPACE_ASSEMBLY   = 'assembly'
  KIND_MESH        = 'mesh'
  KIND_VOXEL       = 'voxel'
  REP_KIND_NAMES   = {0: None, 1: 'voxel', 2: 'mesh'}
  voxel_label(101, 7, 0.53125) = 'node 101 voxel LOD 7 (0.5312)'
  mesh_label(101, 4210)         = 'node 101 mesh (4210 tris)'
```

`local`, `assembly`, `mesh`, `voxel` still occur exactly twice each as quoted literals in
`atreeviewer/core/model.py` (the constant and one other use), and `space_name` remains the only producer
of the two space words: three cited sites, the def and two docstring mentions.

### 5.4 What moved since round 6, and what did not

| quantity | round 6 at `e11385d` | round 7 at `4082ce3` |
| --- | --- | --- |
| label literals under `atreeviewer/` | 5 (3 voxel, 2 mesh) | 5, identical |
| line anchors | model 1312/1317, fallback 1387/1399, facade 2536 | model 1326/1331, fallback 1392/1404, facade 2554 |
| longest shipped label | 30 bytes over 22235 labels | 30 bytes over 22235 labels |
| per tier LOD ranges and rows per LOD | A 0..8, B 0..8, C 0..5, D 0..5 | unchanged, row by row |
| coarse end ties | A 94, B 1, C 0, D 0 | unchanged |
| outward copy | 1343 strings, 60555 characters, `2a5bbe44ca8133ce` | unchanged, and unchanged by this round |
| `_check_row` bound | `max(0, self.row_count - 1)` | same expression, now with a comment block that records the finding |
| facade stale 416 figure | replaced by dev3 with 94 | confirmed 94, and the label re-production moved to `:2554` |
| `_rename.py --gate` | exit 1 (four stale allowlist rows, round 6 section 8.1) | exit 0 |

Every number in the round 6 report that this round re-measured survived the merge. The one round 6
conclusion I now qualify is the line about the row range sentence being "cosmetic": see section 3.1, it
is an inconsistency with four shipped siblings, which changes the recommendation from "accept" to
"change the argument, cost zero bytes".

---

## 6. Commands and results

All commands were run from the repository root of `worktrees/dev1` on branch `dev/1-w8`, with

```
ATREEVIEWER_ASSETS=<this repository>/assets/yoshino_cherry_01
```

exported for the two runs that read the bakes. `python` is a Windows Store placeholder on this machine,
so every invocation is `py`.

| command | result |
| --- | --- |
| `py -X utf8 -m unittest tests.test_model_strings` | `Ran 55 tests in 0.225s` / `OK`; the `tearDownModule` witness printed case bodies 223.6 ms summed, cold label census 104.0 ms, 5 label entries |
| `py -X utf8 -m unittest tests.test_refusal_surfaces` | dev6's file, unmodified, green in the tier: 26 pass, 59 ms (section 6.2) |
| `py -X utf8 docs/review/w8_string_probe.py` | exit 0, five sections, outputs quoted above |
| `py -X utf8 docs/review/w8_label_red_demo.py` | exit 0: baseline green, 7 mutants red, tree green again |
| `py tools/check_ascii.py .` | `ASCII check ok: 149 file(s) clean`, exit 0 |
| `py tools/check_py310.py` | `Python 3.10 check ok: 107 file(s) clean`, exit 0 |
| `py tools/_rename.py --gate` | exit 0, `gate: no actionable hits remain`, `gate: outward copy matches the frozen point (2a5bbe44ca8133ce), 1343 strings` |
| `py tools/_rename.py --freeze` | `1343 strings in 35 files, 60555 characters, fingerprint 2a5bbe44ca8133ce`, `matches the frozen point` |
| `py -X utf8 docs/review/check_anchors.py <the four delivered files>` | exit 0, see section 6.1 |
| `py -X utf8 tests/selftest.py --quick --quiet` | exit 3 at the shipped 50 s guard, see section 6.2 |
| `py -X utf8 tests/selftest.py --quick --quiet --budget 160` | exit 1: `TOTAL 1243 pass, 1 fail, 0 error, 22 skip (0 blocked) in 52.52s`, see section 6.2 |

### 6.1 anchors

```
py -X utf8 docs/review/check_anchors.py docs/review/w8_string_findings.md tests/test_model_strings.py \
    docs/review/w8_string_probe.py docs/review/w8_label_red_demo.py
```

```
docs/review/w8_string_findings.md  anchors: symbol   23, bare    0, locators   27, history    0, scratch   0, generic   0, defects    0 (dated log)
tests/test_model_strings.py        anchors: symbol    0, bare    0, locators    0, history    0, scratch   0, generic   0, defects    0
docs/review/w8_string_probe.py     anchors: symbol    0, bare    0, locators    0, history    0, scratch   0, generic   0, defects    0 (dated log)
docs/review/w8_label_red_demo.py   anchors: symbol    0, bare    0, locators    0, history    0, scratch   0, generic   0, defects    0 (dated log)
TOTAL  files 4, symbol anchors 23, bare numeric cites 0, in-line locators 27, historical cites 0,
       scratch cites 0, generic cites 0, live defects 0, log cites 0
```

exit 0, no `--strict`. Every one of the 23 symbol anchors resolves against the tree at `4082ce3`, and
every one of the 27 locators sits inside the file it names. The run above is the final one: an earlier pass
over this document reported two bare numeric cites, and they became locator pairs on named symbols, which
is the form the checker can actually verify. A draft pass also reported the row numbers of
`tests/test_refusal_surfaces.py` in bare form; those are written as prose line numbers in section 8, since
a cite the checker cannot resolve is worse than no cite.

The three files that report zero anchors deliberately carry no prose cite: the test module states its sites
as data (`EXPECTED_LABELS` and `EXPECTED_REFUSAL_PRODUCERS` hold paths, and the line numbers come out of
the AST scan at run time), so a moved line cannot make the file lie. That matters because four of the
anchors this round cites moved between the two baselines, as section 5.4 tabulates.

### 6.2 the delivered tier

Two runs of `py -X utf8 tests/selftest.py --quick --quiet`, one at the shipped guard and one with the
guard raised, recorded in `cache/w8_quick_default.txt` and `cache/w8_quick_160.txt` (not deliverables; the
figures they hold are reproduced here).

```
  running 19 suite(s) with a 50s budget
  BUDGET EXCEEDED: selftest budget 50.0s exceeded while running suite test_ui_docks
  TOTAL 4 pass, 0 fail, 0 error, 0 skip (0 blocked) in 56.01s of the 50s budget
  the budget was exceeded, this run fails
  quick not recorded, this run stopped at the 50s budget, so its case list is a prefix of the tier
exit 3
```

and, with the same command plus `--budget 160`:

```
  TOTAL 1243 pass, 1 fail, 0 error, 22 skip (0 blocked) in 52.52s of the 160s budget
  load witness (at the start of the run, before the first case) 1.64x stall ... above the 1.60 quiet band
  load witness (when the run ended) 1.11x stall ... inside the 1.60 quiet band
  wall clock import to teardown (harness, not cost)    20855.0 ms
exit 1
```

The tier was then read suite by suite. The two rows that matter for this round, verbatim out of the run:

| suite | pass | fail | error | skip | ms | state |
| --- | --- | --- | --- | --- | --- | --- |
| `test_model_strings` | 55 | 0 | 0 | 0 | 185 | ok |
| `test_refusal_surfaces` | 26 | 0 | 0 | 0 | 59 | ok |

`test_model_strings` is 185 ms of a 52.52 s tier, 0.35% of it, and it is the file this round added.

The one `fail` is `StaticCheckTest.test_no_machine_absolute_paths`, and the note it prints names a
round 5 audit script under `docs/review/` whose module level `ASSETS` constant is a hard coded absolute
path to the shipped bakes on this machine. It is not mine: the file is tracked at the baseline, it entered
tracked docs in the recovery commit `e11385d`, and `docs/review/w6_model_strings.md` section 10 records the
same rule already red at that baseline, then over a different and longer file list, which is what the
fixes that landed since round 6 look like. The whole repair is one line in that file, deriving the path
from `ATREEVIEWER_ASSETS` the way `docs/review/w8_string_probe.py` does, and it belongs to dev4. Editing
another member's tracked file is outside the ownership this round grants, so it is reported as a blocker,
not worked around and not silently accepted.

The guard itself is a standing risk for whoever reads this: the quick tier needs about 53 s of wall clock
on this machine even with no real assets loaded, so it exceeds its own default 50 s budget, and the
`TOTAL` line printed on that path counts only the suites that finished before the abort. `--budget 110`
or higher is the only way to get a citable tier number, and the number printed after an abort must not be
quoted as the tier result.

---

## 7. Where this round disagrees with round 6

1. The row range sentence is not merely cosmetic (section 3.1): four of the five range refusals under
   `atreeviewer/` print an empty range unclamped, and the fifth is the one under review. The fix is an
   argument, not a reword, and it costs no frozen byte.
2. "Three producers of the label sentence" is now a *counted* property of the tree rather than a list of
   three names (section 1.2). Same answer at this commit, different kind of claim, and the census is what
   catches the fourth.
3. The refusal producer counts in the round 6 hand over were `model.py` scoped. On the tree, `representation index %d out of range 0..%d`
   is spelled four times and `node index %d out of range 0..%d` three times (`RefusalSurfaceTest`). A
   freeze gate written against the file scoped numbers would have been wrong.
4. The negative entry guard: round 6 said "unreachable from a shipped asset", which is true and which
   this round reproduces, and the conclusion drawn then ("a fault injection corpus cannot cover it")
   needed the second half it now has: it *is* reachable through the public constructor, so it is
   coverable and covered, and only the asset path is closed.

---

## 8. Not covered, and what blocks it

- **No pixel evidence this round.** The label sentences reach the screen through the hierarchy outliner
  and the pick line, and a screenshot re-record is the leader's gate. This round keeps every outward byte
  where dev2 froze it, which is the precondition for that re-record, not a substitute for it.
- **The 30 byte bound stays an asset measurement.** It is not asserted against the shipped bakes inside
  the quick tier, because loading four bakes costs more than the tier has left; `docs/review/w8_string_probe.py`
  is the place that measures it, and `test_the_bound_is_a_measurement_not_a_guarantee` asserts the
  product can exceed it, so nobody can mistake the number for a contract limit.
- **Candidate A is not applied.** `atreeviewer/core/model.py` is read only for this round, and the
  change needs the leader's ruling because it alters outward visible text even though it does not move
  the fingerprint. It also needs dev6's two pins updated in the same merge.
- **dev6's file was not edited.** `tests/test_refusal_surfaces.py` pins the current bound at `:432` and
  `:439`; the owners are dev6 and dev5.
- **The contract clause is a draft.** `docs/CONTRACT.md` is dev8's file and was not touched; section 2.2
  is written to be pasted after 10.91 and it cites 10.79, 10.80 and 10.82 rather than restating them.
- **Facade label re-production is pinned, not removed.** `atreeviewer/ui/facade.py:FakeController._voxel_reps`
  (def `:2509`) builds the same sentence from a `str.format` literal at `:2554`, which is why the census
  counts it as a producer; removing that duplicate is a dev3 change and this round only counts it.
- **The quick tier is longer than its own shipped guard.** `py -X utf8 tests/selftest.py --quick --quiet`
  aborts at 56.01 s against the default 50 s budget on this machine and prints `TOTAL 4 pass`; only a run
  with `--budget` raised gives a citable tier number. This round's file adds 185 ms to that 52.52 s, but it
  is not what crosses the line, and the harness already prints the advice to raise it. Whoever reads a
  guard-stopped run as a result will read the wrong thing.
- **`test_no_machine_absolute_paths` is red at the baseline and stays red.** Its note names dev4's round 5
  audit script, not a file this round owns, so the repair (derive the asset path from `ATREEVIEWER_ASSETS`)
  is a one line change for dev4, listed in section 6.2.
