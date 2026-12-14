# Round 6, S6-B1: three refusal surfaces turned into tree level constraints

Owner: dev6 (full stack). Base: `main` at `e11385d`. Branch: `dev/6-w7`.
Commits on the branch when this record was written: `48d4dd3` (the pin plus the guard and row range
comments in `core/model.py`), `1ff3fd7` (the producer comments in `cli/_fallback.py` and
`ui/facade.py`, plus the per case cost accounting) and `43d3d38` (the mesh pair read live instead of
pasted); this record is the fourth commit of the round.
Deliverables: `tests/test_refusal_surfaces.py` (new, one file), `docs/review/w6_refusal_surfaces.md`
(this file), and comment only edits inside `atreeviewer/core/model.py`,
`atreeviewer/cli/_fallback.py` and `atreeviewer/ui/facade.py`. No shipped sentence, label
template or published key changed: the outward copy fingerprint stayed at
`2a5bbe44ca8133ce` with 1343 strings in 35 files, before and after.

The three findings are dev1's round 5 audit. They are stated here with the line numbers that
are true in this tree, because the audit's numbers moved when the round 5 merges landed:

| finding | cited as | is now |
| ------- | -------- | ------ |
| negative entry guard | `core/model.py:_voxel_flat:891` | `core/model.py:_voxel_flat` (`:877`), refusal at `:899` |
| empty row range text | `core/model.py:_check_row:1281` | `core/model.py:_check_row` (`:1285`), sentence at `:1296` |
| LOD label producers | `model.py:1312`, `cli/_fallback.py:1387`, `ui/facade.py:2536` | `model.py:voxel_label` `:1326`, `_fallback.py:1392`, `facade.py:2553` |

`ui/facade.py:2536` is the comment block above the loop, not the label: the literal is at
`:2553` inside `FakeController._voxel_reps` (`:2509`).

---

## 1. The negative entry guard -- disposition: REACHABLE, guard kept, now covered

The audit asked for one of two dispositions.

**(i) reachable** -- add the minimal path plus a test that drives a hand built signed array
through it and asserts the exact sentence, or **(ii) defensive-only** -- mark in code why no
shipped asset can reach it and add a test that the read path cannot produce a negative entry.

I took **(i)**, and the same test file also asserts the whole of **(ii)**, because the audit's
premise is half right and the two halves are different claims:

* **No file reaches the guard.** `array_dtypes` (`core/container.py:954`) declares the
  `voxel_representation_indices` column `uint32`, and the degraded reader asks for the same
  `"<u4"` read (`cli/_fallback.py`), so `np.asarray(...).astype(np.int64)` of anything the
  container hands over is non-negative by construction. Measured on a read asset: dtype
  `uint32`, `min 1`, `max 8`, `(cast < 0).any() == False`.
* **The guard is not dead code.** The same array is the third argument of the public
  `HierarchyProjection` constructor (`core/model.py:807`). Any in-process caller that builds
  the column itself reaches the refusal, and so does a caller whose unsigned column is wider
  than the container's, because the `int64` cast wraps values at and above `2**63`. That is
  the shape `atreeviewer/core/resource.py:759` would produce if the column dtype ever moved,
  and it is the reason the sentence is cheaper than the bug.

What the guard replaces is not another error but **no error at all**. With the `raise`
replaced by `pass` in a scratch copy of the tree, the same hand built array is accepted:

```
guard removed -> projection ACCEPTED the negative entry
  rep_index   = [4294967295]   (K_INVALID_INDEX = 4294967295)
  voxels_own  = [0]  reps_own = [1]
  so the node reports no representation and no voxels, with no refusal at all
```

The negative index is gathered through numpy, wraps into the `uint32` result column and comes
back out as the invalid marker. A reader of that projection sees a leaf with no ladder. This is
recorded as a case (`test_the_silence_this_guard_prevents_is_stated`) so the guard cannot later
be deleted as unreachable.

### Measured reachability matrix

One leaf node, one representation row, `voxel_index_offset` 0 and `voxel_index_count` 1, fed to
`HierarchyProjection(nodes, representations, array)`:

```
item 1, the array the guard reads (public HierarchyProjection constructor):
  uint32 [0] (from a file) -> accepted
  int64 [-1]             -> AtreeFormatError: voxel representation index array holds a negative entry
  int32 [-1]             -> AtreeFormatError: voxel representation index array holds a negative entry
  int16 [-1]             -> AtreeFormatError: voxel representation index array holds a negative entry
  int8 [-1]              -> AtreeFormatError: voxel representation index array holds a negative entry
  plain list [-1]        -> AtreeFormatError: voxel representation index array holds a negative entry
  float64 [-1.0]         -> AtreeFormatError: voxel representation index array holds a negative entry
  uint64 [2**63]         -> AtreeFormatError: voxel representation index array holds a negative entry
  uint64 [2**64-1]       -> AtreeFormatError: voxel representation index array holds a negative entry
  uint64 [2**32-1]       -> AtreeFormatError: voxel representation index array names representation 4294967295, past the representation table of 1 rows
  int64 [-1], span past  -> AtreeFormatError: row 0 voxel range [0, 2) is outside the voxel representation index array (1 entries)

column dtype the two readers ask the container for:
  container array_dtypes: uint32
  loaded resource column : uint32, min 1, max 8
  degraded reader column : uint32, min 1, max 8
  cast of the read column below zero: False
```

`uint64 [2**32-1]` is the useful negative control: an out-of-range but non-negative entry is
not claimed by this guard, it is caught one stage later by the table range check. The last line
shows the other ordering fact: the span check keeps priority over the sign check, so a node
whose range runs past the array is reported by range whatever the entries hold. Both orderings
are pinned (`test_the_range_check_still_speaks_first`).

### Was the sentence falsely covered before?

No, and this is worth correcting in the audit record: the sentence appears in `tests/` **zero**
times at `e11385d`. Nothing claimed to cover it, so no fault corpus was lying about this one --
it was simply uncovered, which is the same practical hole. `git grep -n "negative entry"` at the
base commit returns one product site and the frozen copy in `tools/outward_freeze.json`.

### Code marking

`core/model.py:891-898` states the reachability contract above the `raise` (comment only, the
sentence unchanged). Two further comment blocks point from each drifted producer at the lockstep
case: `cli/_fallback.py:1377-1381` and `ui/facade.py:2532-2539`.

## 2. The empty projection row range -- pinned as it reads, recommendation: ACCEPT the behaviour, change nothing this round

Measured on an empty projection (`row_count == 0`) and a two row one:

```
item 2, the row range sentence:
  empty projection row_count = 0
  _check_row(0) -> row 0 out of range 0..0
  _check_row(3) -> row 3 out of range 0..0
  rep_kind_name(3) -> row 3 out of range 0..0
  two row projection row_count = 2
  _check_row(-1) -> row -1 out of range 0..1
  _check_row(2) -> row 2 out of range 0..1
```

The audit is right: `max(0, self.row_count - 1)` clamps the upper bound to `0` when there is no
row `0`, so the sentence names an admissible row that does not exist. The refusal itself is
correct in every case (the caller is never told to retry a valid index), the wording is only
misleading in the empty case, and the range is truthful as soon as `row_count >= 1`.

**Recommendation: accept, do not reword.** Reasons, in the order they matter:

1. `"row %d out of range 0..%d"` is one of dev2's frozen outward sentences: it is a collected
   member of `tools/outward_freeze.json` under `atreeviewer/core/model.py`, next to three sibling
   range refusals (`representation index %d out of range 0..%d` twice, `node index %d out of range
   0..%d`), and `docs/NAMING.md:489` quotes that family of refusal texts. A reword moves the
   baseline, which is dev2's action, and the naming row, which is dev8's. Neither belongs in a
   reachability round.
2. An empty projection is constructible -- `HierarchyProjection` over a zero length node table
   answers `row_count = 0`, which is how the case above was measured -- but no loaded asset reaches
   it: the four shipped files carry 5460 nodes between them and the two readers hand the projection
   a column read straight off the container. So the sentence is visible only to a caller that
   builds an empty projection deliberately, the same class of caller as item 1's hand built array,
   and there the extra `0..0` costs nothing to read.
3. Nothing downstream parses the sentence: no site in `atreeviewer/`, `tools/` or `tests/` matches
   on `out of range` text, and the ladder scan and both readers key on the exception type. So the
   misleading half is a human readability defect, not a protocol defect.

If the owner wants a truthful empty case anyway, the smallest honest change is to name the row
count instead of a range when the projection is empty. That is a **new** sentence, not an edit
of this one, so the freeze must move with it; it also needs one new case in the round 6 file to
stop the two spellings from being confused with each other. I am deliberately not proposing the
exact wording here: that is dev2's register and dev8's table, and the request is the deliverable.

The current text is pinned as it reads, with the misleading case named in the assertion message
so nobody later reads the pin as an endorsement:
`EmptyProjectionRowRangeTest` (`tests/test_refusal_surfaces.py`), four cases, including that the
sentence still has exactly one producer in the product and still sits in the frozen copy set.

## 3. The three LOD label producers -- pinned on three independent axes

The sites, as they read in this tree:

| producer | line | spelling |
| -------- | ---- | -------- |
| `core/model.py:voxel_label` | `:1326` | `"node %d voxel LOD %d (%.4f)"` with `%` |
| `cli/_fallback.py` in `FallbackResource.representations` | `:1392` | the same, with `%` |
| `ui/facade.py` in `FakeController._voxel_reps` | `:2553` | `"node {0} voxel LOD {1} ({2:.4f})"` with `str.format` |

Nothing pinned them together. The audit's own conclusion was right that dev2's fingerprint
cannot do it: the freeze proves the *set* of shipped strings, and a set is unchanged when three
sites move in step.

`LodLabelLockstepTest` pins three axes, and the axes are deliberately not redundant:

1. **Mutual, live, not a constant.** Each template is read out of the live source of the live
   callable (`inspect.getsource` plus `ast`), then each is *rendered* with the three sentinels
   `(101, 7, 0.53125)` and the renderings must be one string. Rendering rather than text
   equality is what makes the `%` and `{0}` spellings comparable, and sentinel order is what
   makes a swapped operand pair visible. No shipped sentence is copied into the test file to act
   as an oracle: the module holds a search needle (`"voxel LOD"`), which cannot pass a drift of
   the sentence around it, and the only label-shaped literal in the file is a probe's deliberately
   foreign proxy, marked as a probe. A fourth copy would stay green while all three producers
   drifted, which is the blind spot reviewer 2 found in `FallbackParityTest`.
   If a producer stops holding the literal, the extractor follows one hop of delegation into
   the product, so the wanted refactor (one helper, two callers) stays green; a site that neither
   spells the label nor reaches something that does fails by name.
2. **Authority, per site.** Each extracted template must still be a member of dev2's frozen
   copy for the file it lives in, read from `tools/outward_freeze.json` as data (no import:
   contract 7 keeps `tools/**` out of the self test path, which
   `tests/test_static_checks.py:344` enforces). This is the axis that sees joint drift.
3. **Behaviour, live callables.** The shipped reader (`AtreeResource.representations`), the
   degraded reader (`FallbackResource.representations`) and the UI double
   (`FakeController.representations`) are each asked for their rows, and every voxel label must
   equal what `voxel_label` prints for the same node, position and error. This catches an
   operand swap at a call site, which a template comparison cannot see.

Plus five in-tree probes in the same class, so the pin is shown to be able to fail without editing
the product: a wording drift, a precision drift and a swapped operand pair must each break the
comparison, and a site that stopped using the shared template must be refused by the extractor --
while a producer that delegates to `voxel_label` must keep passing, so the collapse onto one helper
does not read as a broken pin.

The mesh sentence is pinned the same way and is a pair, not a triple: `core/model.py:mesh_label`
(`:1329`) and `cli/_fallback.py:1404` print `"node %d mesh (%d tris)"`, and the case reads that
template live out of the product, requires it in the frozen copy of both files, and then compares
the two readers row for row over the whole synthetic asset.

### Measured agreement, one synthetic ladder

```
item 3, the three producers as they answer for one node of a synthetic ladder:
  shipped reader  'node 1 voxel LOD 0 (0.8000)'
  degraded reader 'node 1 voxel LOD 0 (0.8000)'
  the helper      'node 1 voxel LOD 0 (0.8000)'
  ui fake         'node 1 voxel LOD 0 (0.0312)'
```

The UI double prints the same *shape* with its own error, because it has no asset behind it; the
pin compares it against `voxel_label` on its own operands, which is the only meaningful
comparison available for a double.

### Teeth: the red and green demonstration

Run against a scratch copy of the tree (a copy of `atreeviewer/`, `tests/` and
`tools/outward_freeze.json` outside the repository, never the delivered files), after deleting
every `__pycache__` in it. The last point matters and cost a false first attempt: a `%.4f` to
`%.3f` edit keeps the source byte length and, copied with `cp`, its mtime seconds -- so
`importlib` reuses a stale bytecode cache, `inspect.getsource` sees the edited text and the
imported code object does not. A demonstration that does not purge caches can report a drift
that the running interpreter never loaded.

Restored scratch, the whole file green (`QT_QPA_PLATFORM=offscreen`, no asset directory needed):

```
=== scratch green ===
purged 6 bytecode directories
Ran 26 tests in 0.050s
OK
```

One producer changed (`ui/facade.py:2553`, `{2:.4f}` to `{2:.3f}`, the other two untouched). Three
cases go red, one per axis:

```
patched atreeviewer/ui/facade.py
FAIL: test_each_template_is_still_the_copy_dev2_froze (tests.test_refusal_surfaces.LodLabelLockstepTest.test_each_template_is_still_the_copy_dev2_froze)
AssertionError: 'node {0} voxel LOD {1} ({2:.3f})' not found in ['no facade', '{0}: {1}', '{0}: {1}', "NAMING 2.B: %s carries the retired key '%s', which no v4 reply answers", "NAMING 2.B: %s carries
FAIL: test_the_real_producers_answer_byte_for_byte_alike (tests.test_refusal_surfaces.LodLabelLockstepTest.test_the_real_producers_answer_byte_for_byte_alike)
AssertionError: 'node 0 voxel LOD 0 (0.031)' != 'node 0 voxel LOD 0 (0.0312)'
FAIL: test_the_three_templates_render_one_sentinel_identically (tests.test_refusal_surfaces.LodLabelLockstepTest.test_the_three_templates_render_one_sentinel_identically)
AssertionError: 2 != 1 : label producers disagree:
Ran 26 tests in 0.052s
FAILED (failures=3)
```

All three producers changed together (`{2:.4f}` and `%.4f` to `.3f` in all three files), which is
exactly the case the audit said the fingerprint cannot see:

```
patched atreeviewer/core/model.py
patched atreeviewer/cli/_fallback.py
patched atreeviewer/ui/facade.py
FAIL: test_each_template_is_still_the_copy_dev2_froze (tests.test_refusal_surfaces.LodLabelLockstepTest.test_each_template_is_still_the_copy_dev2_froze)
AssertionError: 'node %d voxel LOD %d (%.3f)' not found in ['entry %d of the ladder is None', 'entry %d of the representation ladder is %s, which states no %s; ', 'finest_voxel/coarsest_voxel read a R
FAIL: test_the_comparison_rejects_a_precision_drift (tests.test_refusal_surfaces.LodLabelLockstepTest.test_the_comparison_rejects_a_precision_drift)
AssertionError: '%.4f' not found in 'node %d voxel LOD %d (%.3f)' : the anchor template no longer prints four decimals, so this probe has nothing to move: the label precision moved in place, which is
Ran 26 tests in 0.054s
FAILED (failures=2)
```

The two `AssertionError:` lines are cut at 200 columns here because the freeze axis prints the
whole collected copy list of the file it is holding the template against.

The two axes that compare the producers against *each other* -- the sentinel render and the live
callables -- stayed green under joint drift, as the audit predicted, and the freeze axis plus the
in-tree precision probe went red. That is reviewer 2's blind spot closed by an axis that does not
come from the producers themselves. Restoring the scratch returns the file to 26 green (0.054 s),
and the delivered tree was never edited by the demonstration: `git status --porcelain` before,
during and after the three runs lists this record as the only untracked path and no modified file.

## 4. Found and not fixed

* **The mesh label is two producers plus a third short one.** `voxel_label`'s sibling
  `mesh_label` (`core/model.py:1329`) and `cli/_fallback.py:1404` print
  `"node %d mesh (%d tris)"`; `ui/facade.py:2568` prints `"node {0} mesh"` with no triangle
  count. That is a real divergence in the double, and unlike the LOD case it is not a spelling
  difference but a missing field. I did not "fix" it: the double has no triangle row to count,
  the fake is dev3's seam for a UI that must not import the reader, and pinning it as unequal
  would freeze an accident. The pair that ships is pinned (`test_the_mesh_label_pair_still_agrees`),
  the divergence is stated in the comment at `ui/facade.py:2536-2539`, and the question --
  should the double carry a tris count so a UI test can assert on it -- is for the leader.
* **`HierarchyIndex` and `HierarchyProjection` are separate surfaces.** The guard belongs to
  `HierarchyProjection`; `HierarchyIndex.__init__` reaches its own owner index first, and a
  signed array there raises `ValueError: 'list' argument must have no negative elements` from
  inside `numpy.bincount` (`core/model.py:563`), not an `AtreeFormatError`. That is a second,
  undocumented refusal class escaping from the same constructor family. It is dev1's file and
  dev1's seam to widen, so I recorded it rather than changed it.
* **`_deps` asset resolution, `_ladder_scan` reader parity, the tier budget** were not in scope
  and were not touched.

## 5. Commands and raw output

All on `dev/6-w7`, worktree root, `py` (3.13.11) as the interpreter; `python` is the broken
Store stub.

```
py -X utf8 -m unittest tests.test_refusal_surfaces
```

```
tests/test_refusal_surfaces.py measured cost
    fixtures (bake, both readers, the fake controller)      16.0 ms
    cost probe (bake, both readers, pin, renders, baseline)    16.6 ms
    case bodies, summed (the tier pays this)                33.4 ms
    module imports (cold on this interpreter)              107.2 ms
    wall clock import to teardown (harness, not cost)       50.8 ms
    quick tier allowance for this file: 150.0 ms of case work

----------------------------------------------------------------------
Ran 26 tests in 0.050s

OK
```

**Cost of this file in the delivered tier: 39 ms**, read from the harness' own per suite line
below, against the 150 ms allowance the task set -- a quarter of it. The 26 cases are the whole
cost: the module imports the product once, bakes one 7932 byte synthetic asset, and reads four
sources with `ast`. The case body line measured 30.1, 33.4 and 34.7 ms on three standalone
recordings and 26.5 and 34.9 ms on two tier recordings; the `module imports` line is the cold
interpreter cost of running the file by itself and is not what the tier pays, because the tier
imports numpy and the package before it reaches this suite.

```
py tests/selftest.py --quick --quiet        (QT_QPA_PLATFORM=offscreen, ATREEVIEWER_ASSETS set)
```

```
ATreeViewer self test
  interpreter python.exe (3.13.11)
  qt platform offscreen
  assets     ../../assets/yoshino_cherry_01 [A,B,C,D]
  running 17 suite(s) with a 50s budget
  suite test_static_checks            3578 ms   17 pass  1 fail  0 error  0 skip
      StaticCheckTest.test_no_machine_absolute_paths: docs/review/w5_dev4_shape_gap.py:25 <machine root>
tests/test_refusal_surfaces.py measured cost
    fixtures (bake, both readers, the fake controller)      11.2 ms
    cost probe (bake, both readers, pin, renders, baseline)    13.1 ms
    case bodies, summed (the tier pays this)                26.5 ms
    module imports (cold on this interpreter)                4.2 ms
    wall clock import to teardown (harness, not cost)    20502.4 ms
    quick tier allowance for this file: 150.0 ms of case work
  suite test_refusal_surfaces           39 ms   26 pass  0 fail  0 error  0 skip
...
test_refusal_surfaces    26    0     0      0     39     ok
...
  TOTAL 1178 pass, 1 fail, 0 error, 17 skip (0 blocked) in 43.16s of the 50s budget
  load witness pair: start (1.78x stall ...), end (1.33x stall ...) -- the start sample was above
  the 1.60 band and the end sample was inside it
    quick     43.16 s wall, 1179 cases measured ... <- this run
```

The two figures printed for the same thing are the reason the split is printed at all: inside
the harness, wall clock between module import and teardown measures the suites that run in
between (20.5 s on this recording), so it is labelled as harness time and the summed case bodies
(26.5 ms) are the number the tier pays. The tier ran 1179 cases and finished inside the guard.

That run is **not green, and it was not green before my change either**. The single failure is
`test_static_checks.StaticCheckTest.test_no_machine_absolute_paths`, and it names three files this
task does not own -- dev4's recovered round 5 records. Run on its own the case reads:

```
FAIL: test_no_machine_absolute_paths (tests.test_static_checks.StaticCheckTest.test_no_machine_absolute_paths)
AssertionError: ['docs/review/w5_dev4_range_law.py:24 <machine root>',
'docs/review/w5_dev4_replica_stability.txt:13 <machine root>',
'docs/review/w5_dev4_shape_gap.py:25 <machine root>'] is not false : delivered code must not
hardcode a machine path:
Ran 18 tests in 3.916s
FAILED (failures=1)
```

The marker text is written as `<machine root>` in this record, twice over: the rule that fails on
it looks at `.py`, `.wgsl`, `.toml` and `.txt` (`tests/test_static_checks.py:402`), so a `.md`
record cannot add an offender, but a review record that pastes the literal would carry the very
path the rule exists to keep out of the tree. The three offenders are verbatim in the captured
output; only the root is elided here.

The same case is red at the base commit, which recorded 16 suites, and the base run additionally
tripped the guard before finishing because the machine was loaded (start witness 1.64x, above the
1.60 quiet band) rather than because of case time:

```
  suite test_static_checks            4008 ms   17 pass  1 fail  0 error  0 skip
      StaticCheckTest.test_no_machine_absolute_paths: docs/review/w5_dev4_shape_gap.py:25 <machine root>
  BUDGET EXCEEDED: selftest budget 50.0s exceeded while running suite test_ui_docks
  ...
  quick not recorded, this run stopped at the 50s budget, so its case list is a prefix of the
  tier rather than the tier
```

So: 26 new passing cases, 39 ms, 17 suites instead of 16, the same single pre-existing red case,
and this round the tier completed inside its budget (43.16 s of 50 s on a machine whose start
witness was above the quiet band). dev4 owns those three lines.

```
py tools/_rename.py --gate
```

Before (base `e11385d`) and after (this task's three commits plus this record) the gate reports the
same numbers, and it fails for one reason in both:

```
before:  residue 0, kept but unexplained 0, exempt 2717 (recorded-mention 1892), deferred 4, rows used 23 / 27
after:   residue 0, kept but unexplained 0, exempt 2717 (recorded-mention 1892), deferred 4, rows used 23 / 27
both:    gate: no actionable hits remain
both:    gate: the audit's split -- domain residue 0 in 0 files, retained technical names 2717, deferred 4, unexplained 0
both:    gate: cross-references resolve -- every role target names a live identifier and every file:line anchor sits inside its file
both:    gate: outward copy: 1343 strings in 35 files, 60555 characters, fingerprint 2a5bbe44ca8133ce
both:    gate: outward copy matches the frozen point (2a5bbe44ca8133ce), 1343 strings
both:    gate: 4 allowlist rows tolerate nothing: W-POLICY-A42, W-NAMING-PRODUCT, W-HISTORY-CORE, W-HISTORY-UI
         delete them: py tools/_rename.py --drop W-POLICY-A42,W-NAMING-PRODUCT,W-HISTORY-CORE,W-HISTORY-UI --apply
both:    exit code 1
```

**The gate exit code is 1 at the base commit and stays 1; nothing in this task owns the cause.**
`_rename.py:4074` fails on `remaining or unexplained or stale or broken or orphaned or origins or
frozen_code`. Of those seven, only `stale` is nonzero, and it is the four allowlist rows quoted
above: `W-POLICY-A42` (owners dev3/dev5), `W-NAMING-PRODUCT`, `W-HISTORY-CORE`, `W-HISTORY-UI`
(owner dev3). Deleting them is the `--drop` line the tool itself prints, which edits
`tools/_rename.py` -- dev2's file, and the row owners are dev3 and dev5, who have not yet confirmed
that the sites those rows were written to tolerate are gone. That is a blocker for acceptance item
3 in this and every later round, and it is not mine to clear.

This round's files add no naming hit at all. `py tools/_rename.py --only
docs/review/w6_refusal_surfaces.md --all` and `--only tests/test_refusal_surfaces.py --all` each
report residue 0, exempt 0 and `kept but unexplained 0`, and `--only` on each of
`atreeviewer/core/model.py`, `atreeviewer/cli/_fallback.py` and `atreeviewer/ui/facade.py` gives
residue 0 with `kept but unexplained 0` after the comment insertions. One draft of this record did
quote the retired word while explaining why a comment had been reworded, and the tool caught it as
`keep:review-record` under the `docs/review/` scope line; the paragraph is written around the word
instead, which is why the exempt total above did not move from the base.

```
py tools/_rename.py --freeze           exit 0
```

```
outward copy: 1343 strings in 35 files, 60555 characters, fingerprint 2a5bbe44ca8133ce
  what is frozen: non-docstring string literal under atreeviewer/ whose text contains whitespace and at least 6 characters
  verdict: outward copy matches the frozen point (2a5bbe44ca8133ce), 1343 strings
```

```
py tools/_ladder_scan.py --gate        exit 0
```

```
default_lz4.atree  nodes=5 ladders=5  order=0 labels=0 mesh=0 spans=0 readers=0
default_raw.atree  nodes=5 ladders=5  order=0 labels=0 mesh=0 spans=0 readers=0
torture_lz4.atree  nodes=3 ladders=3  order=0 labels=0 mesh=0 spans=0 readers=0
torture_raw.atree  nodes=3 ladders=3  order=0 labels=0 mesh=0 spans=0 readers=0
Tree_Yoshino_Cherry_01_A.atree  nodes=2361 ladders=2361  order=0 labels=0 mesh=0 spans=0 readers=0
Tree_Yoshino_Cherry_01_B.atree  nodes=1573 ladders=1573  order=0 labels=0 mesh=0 spans=0 readers=0
Tree_Yoshino_Cherry_01_C.atree  nodes=1235 ladders=1235  order=0 labels=0 mesh=0 spans=0 readers=0
Tree_Yoshino_Cherry_01_D.atree  nodes=291 ladders=291  order=0 labels=0 mesh=0 spans=0 readers=0
==========================================================================
10.79 check: 5476 nodes, 5476 ladders, 0 findings
  both readers return the stored span, label from stored position, mesh last
```

The label column is the one this task is about: the pin changed no producer, so the scan that
reads labels off both readers over every shipped node still reports zero findings, on 5460 real
nodes and 16 synthetic ones.

```
py tools/check_ascii.py     -> ASCII check ok: 135 file(s) clean        (exit 0)
py tools/check_py310.py     -> Python 3.10 check ok: 101 file(s) clean  (exit 0)
```

Both new files are inside the scanned set, which was verified rather than assumed: the enumeration
helper reports `docs/review/w6_refusal_surfaces.md` and `tests/test_refusal_surfaces.py` among its
135 targets, and 101 of those targets are `.py`. The ASCII scan walks the working tree, so the
count does not change when the files move from untracked to committed -- the number above is the
same run with this record on disk.

### The sweep, as one table

| command | exit | what it proves here |
| ------- | ---- | ------------------- |
| `py -X utf8 -m unittest tests.test_refusal_surfaces` | 0 | 26 cases green, 33.4 ms of case work |
| `py -X utf8 tests/selftest.py --quick --quiet` | 1 | 1178 pass, 1 fail -- the fail is dev4's, red at the base too; my suite 39 ms |
| `py tools/_rename.py --freeze` | 0 | outward copy unchanged at `2a5bbe44ca8133ce` |
| `py tools/_rename.py --gate` | 1 | residue 0, unexplained 0, anchors resolve, copy matches -- only the 4 stale rows fail, at the base as well |
| `py tools/_ladder_scan.py --gate` | 0 | 5476 ladders, 0 findings, both readers still agree on labels |
| `py tools/check_ascii.py` | 0 | 135 files clean, this record and the new test among them |
| `py tools/check_py310.py` | 0 | 101 python files clean |
| scratch `green` / `one` / `all` | 0 / 1 / 1 | the pin fails on one producer drift and on joint drift, and passes restored |

## 6. What the next round can tighten, in priority order

1. The four stale allowlist rows, so `--gate` can reach exit 0 (dev3 and dev5 confirm, dev2
   drops). Until then every round in this repository reports a red gate for a reason that is not
   its own.
2. `docs/review/w5_dev4_*` machine paths, so the quick tier is green for the first time in two
   rounds (dev4, three lines).
3. `core/model.py:563`: a signed array reaching `HierarchyIndex` escapes as `numpy.ValueError`
   instead of `AtreeFormatError`. One dtype coercion or one earlier refusal turns it into the
   documented shape (dev1's file, and my item 1 evidence says exactly which array shape does it).
4. The mesh label double (`ui/facade.py:2568`) -- a decision, not a defect hunt.
5. If the team later wants a single label producer instead of a lockstep pin, the pin already
   tolerates it: the extractor follows delegation, so collapsing `:1392` and `:2553` onto
   `voxel_label` turns green without editing this file, and the freeze axis keeps the surviving
   sentence honest.

## 7. Which case holds which claim

`tests/test_refusal_surfaces.py`, 26 cases in five classes. Run it with
`py -X utf8 -m unittest tests.test_refusal_surfaces`, or a single class by name.

| class | cases | holds |
| ----- | ----- | ----- |
| `NegativeVoxelEntryGuardTest` | 7 | the guard is reachable through the public constructor for every signed spelling and for `uint64` at and above `2**63`; the same sentence comes back each time; the silence it prevents is stated; the range check keeps priority; an in-range signed array is accepted, so the refusal is about sign and not about size; the sentence has one producer |
| `VoxelIndexColumnUnsignedTest` | 4 | the container table, the shipped reader and the degraded reader all ask for an unsigned four byte column, and a projection built from the read column never refuses on sign -- the file half of the disposition |
| `EmptyProjectionRowRangeTest` | 4 | the empty projection names `0..0` for rows 0 and 3, `rep_kind_name` reports through the same check, a two row projection names the range that exists, and the sentence still has one producer inside the frozen copy set |
| `LodLabelLockstepTest` | 10 | the three axes above, the mesh label pair read live and held against both frozen copies, and five in-tree probes: four that must reject a drift (wording, precision, swapped operands, a site off the template) and one that must tolerate a producer delegating to `voxel_label` |
| `CostGuardTest` | 1 | replays the whole module once and fails at or above the 150 ms allowance, so a later edit that makes this file expensive goes red instead of eating the tier budget |
