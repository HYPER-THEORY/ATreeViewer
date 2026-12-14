# Order impact: what breaks when LOD0 stops meaning "coarsest"

Prepared by dev7 for the atree v3 -> v4 migration and re-measured by dev8 on the shipped
2026-12-13 bake. Scope is the **representation order reversal only**: the header and the
instance-layout changes are dev3, dev4, dev6 and dev8's territory, named here only where an
ordering conclusion depends on them.

Nothing in `atreeviewer/` was modified; the files that task added are this document and
`tools/_order_scan.py`, a read-only byte probe. **Section 0 is the current measurement.**
Sections 1 to 4 are dev7's snapshot of the tree before the rename; read them as history.

--------------------------------------------------------------------------------
## 0. The measured fact

`tools/_order_scan.py` parses the container straight from the builder's field
table (168 byte header, `counts u32[12] @ 120`, element sizes
`(1, 52, 76, 4, 64, 12, 64, 12, 4, 1, 20, 1)`) and **does not import
atreeviewer**. That is deliberate: the question "what order does the file store"
must not be answered by the reader that is under change. `--v3` runs the same
probe against the retired 240 byte layout so the two generations can be compared
byte for byte.

Reproduce:

    py tools/_order_scan.py <path>...          # v4 layout
    py tools/_order_scan.py --v3 <path>...     # retired layout

Re-measured 2026-12-13 on the shipped bake; keys `nodes`, `representations`, `vci_entries`:

    asset  fmt  nodes  representations  vci    multi level  increasing  desc  tied coarse end
    A      4    2361   1236            8888   1181        1087        0     94
    B      4    1573   842             5656   787         786         0     1
    C      4    1235   637             4039   618         618         0     0
    D      4    291    165             920    146         146         0     0
    D      3    291    167             922    147         0           147   n/a, archived bake

The `order` key is `cache/w3_numbers/constants.json`; the probe prints retired column labels,
and every `payload_size` equals `sum(counts * element_size)` and the decompressed length on
all four assets, so the table is the real array table. Four independent conclusions:

1. **The ladder direction flipped.** `v3 D` stores 147 strictly descending
   `lod_error` sequences; `v4 D` stores 146 ascending ones; A, B and C are 100
   percent ascending with zero descending and zero mixed. The probe calls a span
   ascending when no pair decreases, so tied slots count as ascending; the zeros in
   the `desc` column and in the `mixed` / `flat` lines of the full output are the
   load-bearing numbers. The reversal is in the file, as the builder comment says,
   not in our reading of it.
2. **It is non-decreasing, not strictly increasing.** 94 of A's 1181 multi-level spans and 1 of
   B's 787 repeat the *coarsest* value in the last two slots; C and D repeat it nowhere, and no
   node repeats the finest (keys `ties_coarse_end`, `ties_fine_end`). Tier A node 55, nine levels:

       0.001795, 0.002628, 0.003848, 0.005634, 0.008249, 0.012078, 0.017683,
       0.025890, 0.025890   (key `tied_spans_first20`; dev7's ten-level tier D ladder was pre-dedup)

   Any new corruption gate on the ladder must therefore be **non-decreasing**; a strictly-
   increasing gate rejects 94 spans on tier A and one on tier B, so it fails on two of the four
   shipped files. 10.82 took it, and `core/container.py:validate_tree` stage 4 enforces it on both readers.
3. **The ties are at the end that `default_representation` selects.** "The coarsest level" is
   not a unique representation on those 94 tier A and 1 tier B nodes, so every tie-break we keep
   is an observable choice, not an implementation detail. See section 3, R3, and 10.80.
4. **The old FORMAT.md 8.1 sentence was false in both directions.** It claimed the
   stored order is coarse to fine *and* that the reader preserves it. The first half is
   what flipped; the second half was never literally true, because `representations()`
   sorted. 10.79 deleted the sort, so section 2 below reads as the pre-change snapshot.

Shape of the shipped trees, `v4 D` and `v4 C`, measured with the same probe:

    D: 291 nodes = 145 internal + 146 leaf
       internal: every one carries exactly 1 voxel level, 0 carry >= 2
       leaf    : every one carries >= 1 voxel level AND a mesh representation
    C: 1235 nodes = 617 internal + 618 leaf, same distribution (leaf spans 5 or 6 levels)

Three consequences that reorder the risk list:

* On a real asset, the "internal node takes its coarsest voxel level" rule is
  **vacuous** -- there is exactly one level to take. A positional bug in that
  branch cannot be caught by a real asset test; it can only be caught by a
  fixture. That is a property of these builds, not of the format: the archived v3
  tree of the same asset gives the root three levels. This is why several of the
  highest-risk items below are silent.
* On a real asset, `default_representation` for a leaf always returns the mesh
  (branch two), so the meshless-leaf branch (branch three, the one that reads the
  list end) never fires on shipped data either.
* What *does* change on a real asset is the ladder a person sees: 1181 nodes on
  tier A relabel their whole pick list, and every `pick <index>` argument changes
  target.

For completeness, `node.lod_error` is **not** a positional field and needs no
change. Measured on D it satisfies one exact identity, and nothing else:

    node.lod_error == max(levels) * instances[node.instance_index].max_scale
                       146 / 146 multi level nodes, tolerance 2e-4
    node.lod_error == stored[0]    0 / 146   (v4)    34 / 147  (archived v3 D)
    node.lod_error == stored[-1]  33 / 146   (v4)     0 / 147  (archived v3 D)
    node.lod_error == min(levels)  0 / 146   (v4)     0 / 147  (archived v3 D)

The 33 exact matches are the leaves whose instance `max_scale` is 1.0; the rest
sit slightly above `max(levels)` by exactly that scale factor. So `node.lod_error`
is the **coarsest** error of the ladder in assembly space. Its meaning is untouched
by the reversal, and it was never "the first stored entry" even in format 3. The
builder agrees, from its own source: `AssemblyTreeEncode.cpp` fills
`node.lodError = getMaxError(...) [* instance.maxScale]` and
`parentMinError = getMinError(child)` -- both value-based scans, never slot
indexes. No viewer code reads a ladder position to obtain it either
(`core/resource.py:890`, `cli/controller.py:1421` only copy it into summaries), and
nothing branches on `parent_lod_error`.

That last point is worth carrying into section 5: the tool that *writes* these
files names its ladder ends by value, not by position. Positional reads on our
side are the deviation.

--------------------------------------------------------------------------------
## 1. Three different "orders" are being conflated

The repository currently uses one word for three things, which is why this change
is easy to get wrong. Naming them is most of the fix.

    stored index   the position of a representation inside
                   voxel_representation_indices[voxel_index_offset .. +count)
                   v3: coarse -> fine.   v4: fine -> coarse.
    error rank     the position after sorting by lod_error magnitude
                   descending (0 = biggest error = coarsest)
                   what representations() returned at dev7's snapshot; 10.79 retired it
    label number   the integer in "node %d voxel LOD %d (%.4f)"
                   today = stored index, so LOD 0 = finest (`core/model.py:voxel_label`, `:1326`)

The ruling is 10.79: **stop sorting, publish the stored index, and let LOD 0 be**
the finest. `stored index == label number` holds on the core side and `error rank` is
computed nowhere there; `cli/_fallback.py:representations` walks the span, so the two readers agree.
Getting the change into every consumer at once is the rest of the task; half-migrating
is what produces a picture that is wrong but quiet, which is what 10.79 forbids.

--------------------------------------------------------------------------------
## 2. Why the reversal does not fail on its own today

`atreeviewer/core/model.py:689` `representations()` no longer ends with what dev7 quoted:

    order = np.argsort(-errors, kind="stable")     # old model.py:496, deleted by 10.79

so it used to **re-impose coarse -> fine no matter what the file stores**. The v4
container migration alone (dev3, committed as `9a0f03b` on `dev/3`) therefore did not
visibly change the viewer: the sort silently absorbed the reversal and the labels kept
saying LOD 0 = coarsest. That shield is gone in `core/` and still active in the CLI copy.

That was the single most important structural fact at dev7's snapshot.

* Nothing broke loudly when dev3's change landed. The suite then asserted descending
  `lod_error` on the *output of the sort*, so it stayed green; the order claims now name
  the stored list directly, at `tests/test_cli_end_to_end.py:2748-2753` and `:1336`.
* Honouring 10.79 flipped the meaning of every one of those assertions, and the flip is a
  **semantic relabel**, not a crash: code that reads `reps[0]` keeps running and starts
  drawing the wrong level. `test_core_format.py:1728` and `:1725` are the surviving form,
  "the published list is the stored order, LOD 0 first".
* Corollary, still open: the reversal had to land as one reviewed change across
  `representations()`, `default_representation()`, `voxel_label()`, the CLI degraded copy,
  the oracle, the fixtures and the tests. The core side and the fixtures landed; the oracle
  copy at `cli/_fallback.py:representations` (`:1357`) walks the span as stored, which closed the half 10.79 left open.

The missing gate is also gone: R8 became 10.82. Grepping `monoton|strictly|non-decreasing`
in `atreeviewer/core/` now finds the ladder rule at `core/container.py:validate_tree` (`:764-776`),
mirrored at `cli/_fallback.py:_check_voxel_spans` (`:1106-1111`), beside the *brick* rule in the file
(`core/resource.py:615-626`). A file whose per-node chain decreases is refused by name; a
because 94 tier A spans and one tier B span are tied and shipping.

--------------------------------------------------------------------------------
## 3. Impact list, ordered by risk

Severity = (how likely to be hit) x (whether it fails loudly). "Silent" means the
wrong level is drawn, or the wrong tick appears, with no exception and no red
test.

### R1. `pick <integer>` changes target silently -- CLI grammar
`cli/controller.py:1446` `representations()`, reached from `_match_representation`
(`_match_representation`, `:1575`), documented at `cli/protocol.py:61` and the `pick` row at `:64`.

    if 0 <= number < len(reps):
        match = reps[number]           # index branch wins
    else: ... representation id fallback

* Assumption at dev7's snapshot: `reps` was coarse -> fine, so `pick 11 0` was node
  11's coarsest proxy and `pick 11 5` a mid level. It is the stored order now.
* After the change: the same line selects from the opposite end. The mesh keeps
  its slot only by luck (it is still appended last).
* Failure mode: **fully silent.** An integer is in range before and after, so no
  error is possible. Every recorded repro, acceptance note, bug report and shell
  history that says `pick N k` now means a different level.
* Fix, landed: index semantics stay (they are the documented grammar) and the position is
  visible in the reply -- `representations()` stamps `"index"` at `controller.py:1467` and
  `_representation_row` carries `lod_error`. What changed is the *human* prose: the verb
  description is now "representations of one node, in stored order: voxel levels from LOD0
  (finest), then the mesh appended after them" (`protocol.py:61`), and the `pick` row
  (`protocol.py:64`) says a number is that node's representations row first and its
  representation index otherwise.

### R2. `node_summary` becomes internally contradictory -- two keys, two directions
`core/resource.py:850-890` (`node_summary`, its reads at :877-:878), built from `hierarchy.representations`.

    "voxel_representations": voxels,             # :887  node_voxel_representations -> stored
    "representation_labels": [rep.label ...],     # :898  representations()   -> stored order

* Assumption at the snapshot: stored == sorted, which v3 guaranteed. The docstring then
  stated the labels were "coarse to fine with the mesh last"; that sentence is retired.
* After the change: if only `representations()` is switched, the two agree again;
* The hazard dev7 described is closed: one source feeds both keys. `node_summary` reads
  `hierarchy.node_voxel_representations(index)` (`resource.py:877`, defined at
  `model.py:659`) for `voxel_representations` and `hierarchy.representations(index)` for the
  labels, and 10.79 makes the second consume the first verbatim, so neither can be sorted.
* Failure mode: **silent**, and it is in the payload both the UI inspector and the
  CLI `describe` render.
* Fix, landed: `node_voxel_representations` is the single source of the ladder and
  `representations()` calls it at `model.py:709`, so both keys come from one place. The
  docstring says LOD 0 is the finest level (`model.py:691-707`), and the summary shape is
  asserted by `tests/test_core_format.py:1728` and `:1725`.

### R3. The coarsest level is not unique; the tie-break must be decided, not inherited
`core/model.py:1163-1184` (`HierarchyProjection._build_representatives`, def `:1142`,
with `err > coarse_err` at `:1175` and `err < fine_err` at `:1180` -- the symmetric pair
10.80 rules), and `core/resource.py:326-365`. The sort dev7 cited at `model.py:496` is gone from the merged file.

* Assumption at the snapshot: "the coarsest is the *first* stored entry among the maximum
  errors and the finest the *last* among the minimum ones", both expressed against the
  stored order, which had flipped. `model.py:1149` states the surviving rule instead.
* What moved: the old code took the coarsest with `>` and the finest with `<=`, so a finest
  tie resolved to the *later* entry while a coarsest tie resolved to the earlier one. Both
  comparisons are strict today, which is exactly 10.80's single tie-break: the smallest LOD
  number wins at either end. Since 94 tier A spans and one tier B span repeat the coarsest
  value, `default_representation` changed representation on that fraction of leaves when the
  direction flipped, and it is observable today: the tied pair is at the coarse end of a leaf
  ladder, not hidden behind an internal node. Only `coarsest_voxel` and `finest_voxel` name
  the ends, and `cli/controller.py:_coarsest_voxel` / `_finest_voxel` reimplement them by value, not slot.
* Failure mode: **silent** and asset-dependent; the batch path
  (`HierarchyProjection.rep_index`) and the per-node path (`default_representation`) can pick
  different members of a tie if one is updated and the other is not.
* Fix: state the tie-break in one sentence and make both implementations use it.
  Recommended wording: "among representations with equal `lod_error`, the one with
  the smaller LOD number (the earlier stored entry) wins" -- one rule for both ends. That is
  the wording `model.py:1149` and `resource.py:343-350` now carry, and the asymmetric pair
  dev7 measured (`>` for coarsest, `<=` for finest) is gone. Positional `rows[0]` /
  `rows[-1]` no longer appear in either path, which is R4's outcome rather than its risk.

### R4. `default_representation` is implemented twice, and the two copies have opposite robustness
`core/resource.py:326-365` versus the batch twin `core/model.py:1134-1191`, both feeding the
same UI bundle keys: the facade representation rows and the outliner's badge and tick. The
cites dev7 wrote (`resource.py:329-348`, `model.py:917-966`, `facade.py:1025`, outline
`:338-340`) predate the rename and the flip, so they are quoted here as the snapshot.

* `resource.default_representation` answered branch one with `reps[0]` (then `:344`) and
  branch three with `reps[-1]` (then `:348`) -- pure position. 10.81 removed both reads:
  `:357` calls `coarsest_voxel(reps)` and `:365` calls `finest_voxel(reps)`.
* `HierarchyProjection._build_representatives` answered the same two questions by scanning
  values (`coarse_err` / `fine_err`), which is why it stayed correct untouched and why the
  two paths agree today; 10.80 makes the parity test prove it node for node.
* **Closed on the core side.** The badge, the menu tick (`representation_ref`) and what
  `pick` restores follow one value rule, so the split dev7 predicted cannot occur in `core/`.
* Fix, landed: the positional branches are gone and the two helpers own the ends.
  `core/resource.py:343-350` says so and names the batch twin as the reason. CONTRACT 10.2
  and 10.70 keep one facade owning the rule; R5 and R7 are where it is still split.

### R5. The CLI's degraded copy of the rule hard-codes the old ends
`cli/controller.py` routes both ends through `_voxel_endpoint` (def `:504`), which prefers the
imported owner and only then scans by value: `_coarsest_voxel` (`:538-545`) and `_finest_voxel`
(`:548-550`), used at `:1566`, `:1570` and `:1607`; the `reps[0]`/`reps[-1]` reads are gone.

* The comment that used to state the invariant out loud ("representations() arrives in
  descending lod_error order, so reps[0] is the coarsest level and reps[-1] the finest") is
  retired; `:150-153` names dev1's helpers as the only authority for that answer today.
* `tests/test_static_rules.py:1083-1110` still compares the degraded copy against the owner
  node by node, so **this one fails loudly** whenever the two disagree -- but dev7's coverage
  point stands. On the shipped trees a leaf always owns a mesh (branch two, kind based and
  order insensitive) and an internal node owns exactly one level (key `internal_census`), so
  branches one and three never separate on real data. The tied shape does exist, on 94 tier A
  spans, and it sits at the coarse end of a leaf ladder where the mesh append hides it from
  `default_representation`; the parity test can still pass while both copies disagree.
* Fix: the helper is shared (R4), so what is owed is the fixture -- a meshless leaf whose ladder
  has >= 2 levels and a duplicated coarsest error, the only shape that separates the two ends.
`tests/fixtures/synth_assets.py:write_shape_asset` refuses a meshless leaf (`:794`), so it is owed.

### R6. `representations()` itself: the sort, the rank, and the docstring
`core/model.py:representations` (def `:689`, docstring `:691-707`); `voxel_label` `:1318-1326`
with its stored-rank doc; the mesh append after the voxel levels is prose at `:701-706`.

* **Landed as written.** `np.argsort` is gone, `enumerate` over the stored span is the rank
  source so LOD 0 is the first stored entry = the finest, and both docstrings were reworded
  (`model.py:representations` `:691-707`, `voxel_label` `:1322-1324`). The mesh append stays last, so the list is
  deliberately **not** monotonic in error: fine -> coarse, then the exact mesh at 0.0. That is
  written down (R9), because "the last entry is the finest" was true for two reasons before
  and is true for neither now. The degraded reader is the exception, and it is R7's subject.
* Failure mode if missed: total relabel, silent.

### R7. The oracle sorts no more -- the degraded reader mirrors the core reader
`cli/_fallback.py:representations` (`:1357`) walks the span it is handed, and `cli/_fallback.py`
says so at `:31-35` and `:1358-1372`: the core returns the stored order and forbids a sort
(`core/model.py:representations`, `:689-707`); the mirror names the old failure instead:

        for lod_index, representation in enumerate(levels):  # _fallback.py:1377, no sort
            representation = int(representation)         # :1378, the place is the stored index

* 10.79 says entry 0 is LOD 0, the finest voxel level, and the LOD number is the stored position.
   The fallback answers fine -> coarse now, so its rank, the label it prints (`:1387`), and the
   premise in `:1369-1371` are the current reading. `FallbackParityTest` still compares two
   readers, not a reader against the ruling, so the guard that matters is the mirror's gate.
* Fix, landed: the sort is deleted, the rank is the position in the stored span, and the
   docstring carries the measured cost of the old reading (`:1277-1279`, 146 of D's 291 nodes).
   The gap was not closed by sorting the product side: the cross-check exists to catch exactly
   that, and 10.79's mirror rule says the degraded reader may be neither looser nor stricter.

### R8. A mis-ordered ladder is refused now -- this item became 10.82
`core/container.py:validate_tree` (`:747-776`) carries the check. The semantic checks dev7 named moved:
the brick offset rule is at `core/resource.py:615-626`, and `_fill_voxel_space` is now
`core/model.py:590`, which is where the rename left it rather than dev7's `:340-432`.

* Failure mode at the snapshot: nothing failed, because the sort hid the direction and nobody
  asked the file to keep it. Both halves are closed on the core side.
* Fix, landed: one validation, cheap and vectorised -- each node span's `lod_error` steps are
  non-decreasing (ties allowed) and every voxel entry carries a positive error. It is mirrored
  at `_fallback.py:_check_voxel_spans` per dev6's "no looser than the product" rule, and the message
  names the node, both values, the representation id and the payload byte in one ASCII line;
  CONTRACT 10.82 quotes the frozen sentence.
* It is deliberately **not** strictly increasing: 94 of the 1181 tier A multi-level spans and
  one of tier B's 787 would be rejected as corrupt (section 0, finding 2).

### R9. UI text, menus and the pick list order -- landed, and the stand-ins are retired
`ui/hierarchy_outline.py:2139-2191` (`build_representation_menu`), reached through
`representations_of` `:1922` and `facade.representation_items` `facade.py:1039-1069`.

* dev7's worry was that the menu listed rows in list order with no sort of its own, so a
  reader going top-to-bottom would flip ends with the stored order. It no longer does: the key applies at `:2171`
  sorts with `_ladder_sort_key` (`:189-203`), LOD 0 = finest on top, coarser below.
* The slot comes from the row's `lod_error` through `lod_index_of`, never from the position the
  session listed it at, so a producer still returning the retired coarse-to-fine list gets a
  menu that reads the same way as everywhere else. A mesh, or a row the session refused to
  number, sorts after every LOD and keeps its relative order, because `sorted` is stable.
* The label string is unchanged byte for byte; only what its integer means moved. That is the
  ruling NAMING.md Q9 asked for, and the menu never counts positions to build one.
* `representation_items` stopped stamping `index` with the list position (`facade.py:1065-1068`
  records the reason): after the flip that key read as "the LOD number" and is not, because the
  mesh row sits in the same list. `facade.py:2426` and `:2435` still stamp `index`, but for material rows.
* All three list-end stand-ins are gone. `ui/facade.py:default_representation` answers `None` and
  reports (`:884`, note at `:890`); `ControllerBridge.default_representation` (def `:3501`)
  reads the door plus `chosen_representation` instead of falling to `entries[0]`.
* The badge is representation-based (`hierarchy_outline.py:417-420`: `"vox {0}"` and
  `"mesh {0}"` of `representation_index`), so it never named a ladder end and is order blind.
  Nothing in this item waits on code; R7 closed the degraded half in `cli/_fallback.py`.

### R10. The in-process fake tree follows the new rule and records it in comments
`ui/facade.py:FakeController._voxel_reps` (`:2509-2564`, fine-to-coarse note `:2517-2525`,
`for lod_index in range(levels)` with a rising error at `:2532-2534`, `"lod_index": lod_index` at
`:2544`) and `ui/facade.py:FakeController.default_representation`.

* dev7's warning comment -- "every consumer that trusts section 3 ... takes the list end for the
  finest level and draws the coarsest one" -- was the clearest statement of the hazard in the
  repository. The fake now writes the stored direction, so the hazard moved to any test that
  still hard-codes the old reading, which is R11's list.
* `default_representation` no longer picks an end of the list: a branch goes through
  `coarsest_voxel` (`:2727`), a meshless leaf through `finest_voxel` (`:2732`), and a row set
  that states no error is answered only by `sole_row` when it holds exactly one candidate.
  The three branches match the owner's, which is what CONTRACT 10.2 asks of a stand-in.
* Still worth adding here, and not open in the product: mirror R8's tie shape (one duplicated
  coarsest value) so the UI exercises the shape the shipped assets have. Internal nodes keep
  more than one level on purpose (levels at `:2510`, comment `:2528-2531`) -- every internal node of all four files
  carries exactly one -- which is why the coarsest branch is only ever exercised by this fake.

### R11. Tests that assert the retired direction, or that will pass for the wrong reason
Full list in section 4. Two deserve a call-out here.

* Loud, and three of the four are inverted rather than deleted:
  `tests/test_cli_end_to_end.py:1399` reads "voxel levels must be listed fine to
  coarse", `tests/test_core_format.py:1755` asserts that direction per node, and
  `tests/test_format_synthetic.py:420-432` replaced a set-vs-own-sort check with one.
* **Quiet, and one of the two is now a real guard**: `tests/test_cli_end_to_end.py:2782-2783`
  asserts `kinds[-1] == "mesh"` and refuses a second mesh row, which hold under
  either direction, so that pair proves nothing about order. What dev7 called a tautology
is a check now: `:2796` compares the reader's levels against the `stored` slice of the
id array and `:2797` against `sorted(stored)`, and no `rep.cluster` read survives in the
file, because A11 landed. The fallback-sort pin is gone too: `test_the_fallback_never_replaces_the_default_reader` `:4639` is the new one.

### R12. The fixture corpus now writes an **ascending** span, which was the gate's blocker
`tests/fixtures/synth_assets.py:294-298` builds `branch_levels` as `[0.125, 0.25, 0.5]` and
`leaf_levels` as `[0.2, 0.4]`, fine first. The writer no longer trusts the caller either:
(`tests/fixtures/synth_atree.py:order_voxel_chain`, def `:683`) sorts every stored chain by
`lod_error` ascending, so the bytes carry LOD 0 = finest whatever order a call site listed.
`VoxelSpec` (def `:648`) refuses a non-positive error at `:650-651`: R8's other half.
dev7's `add_part` is `add_group` / `add_voxel_representation` now, and what a placement draws
comes from the node table rather than a source index, so there is no verbatim list left to flip.

* dev7's read was that the writer emitted the caller's order verbatim while every call site
  passed a decreasing list, so the whole corpus contradicted the v4 rule. Both halves are
  closed: the call sites are fine-first and the builder fixes the order itself, so a fixture
  that forgets to sort still cannot write a retired ladder into a v4 asset.
* The direction is written into the manifest rather than assumed. `chain_evidence`
  (`:702-790`) records `monotonic` and `direction` per node (`:786-787`), and a deliberately
  descending chain is labelled `descending_chain` (`:1333`, `:1384`, read back at `:3109`), so R8's
  reject path has a fixture instead of only an assertion in a test body.
* `tools/_order_scan.py` was not re-run, but the fixture corpus is no longer unmeasured:
  the four files under `cache/selftest/synth/` were v3-era copies that `tests/harness.py:192`
  reuses by path without a version check, so loading one raised a format 3 refusal rather
  than a layout complaint. Deleting that gitignored cache rebuilt them as container 2 /
  format 4 / flags 1 or 0, and `tests/test_format_synthetic.py` answers 31 of 31 on them.
* dev7's two uncovered shapes now have dedicated fixtures: `synth_assets.py:write_tie_asset`
  (def `:542`) writes a coarse-end tie of 0.125, 0.5, 1.0, 1.0, a fine-end tie
  and both, plus a `swap` variant that lists the tied pair the other way, and `synth_assets.py:write_shape_asset`
  (def `:681`) gives an internal node 0, 1, 2 or 3 levels or removes it (`SHAPE_FAULT_KINDS` `:528`).
* Consequence for R8, closed in the safe order: the writer emits fine -> coarse and the gate
  in `core/container.py:validate_tree` accepts that order, so no synthetic asset is red because of
  its shape. The mis-attributed failure dev7 predicted does not fire. The caller's list order
  survives only as the tie-breaker inside `order_voxel_chain`.
* Consequence for the tests: the meshless multi-level leaf now exercises branch three of
  `default_representation` with the finest level at the front of the list, so a positional
  read of `rows[0]` fails there in the new direction instead of passing for the wrong reason.
  Consumer test line numbers move under dev6, which is why section 4 lists sites by name too.
* Failure mode now: loud and correctly attributed. Nothing here waits on the leader, including
  the "report instead of raise for one wave" option dev7 left open, because the gate raises
  on both readers and neither a shipped asset nor a generated fixture trips it.

### R13. The documentation narrative is refreshed; the measurement tools are the remainder
dev7 listed `docs/FORMAT.md` 8.1 at `:442-460`, the node table row at `:113`, and `docs/CONTRACT.md`
spots at `:180`, `:720-722`, `:741-742`, `:4279-4280`, `:4579`, `:4806`, `:4809`, `:4952`,
`:5036`. Those addresses are the pre-refresh file: both documents changed in the 2026-12-13
documentation wave, so read the claims below, not the line numbers that started this item.

* Both files now state one direction as current fact. FORMAT.md 8.1 and its status row
  (`docs/FORMAT.md:1220`), CONTRACT rulings 10.79 to 10.82, and the container facts in FORMAT
  2 and CONTRACT 2 all say stored order, LOD 0 = finest, mesh appended last, ties legal. The
  retired layout survives only in sections labelled historical, per the user's 2026-12-13 ruling.
* `docs/CONTRACT.md:4280-4281` now names its ranks and points at 10.84, so the sentence is
  not stale, but the table under it still publishes levels 5 and 3 counted in the direction
  10.79 retires. Re-deriving them is measurement, and it belongs with `tools/pixel_baseline`.
* The tools are closed too, and neither needed a documentation change: `tools/_nvab.py`
  normalises the row key once (`:192-193`) and prints `rep=` off `representation_index`
  (`:196-197`), and `tools/_nvdata.py` reads `rep.representation_index` everywhere it
  asks for geometry (`:76-85`).  The retired word is gone from both files, which the gate
  now proves rather than asserts: `py tools/_rename.py --gate` reports no hit under
  `tools/_nvab.py` or `tools/_nvdata.py`, and their comments name the new spelling.
* What the tools still do by position, and may: both select the mesh row with
  `[r for r in reps if r["kind"] == "mesh"]`, which reads the kind, not the end of a list.

--------------------------------------------------------------------------------
## 4. Per-file inventory

Counts are order-dependent sites found by reading, not raw grep hits.
`cache/` is gitignored scratch from earlier waves and is excluded deliberately.

    file                                        sites  current status after the 2026-12-13 re-read (dev8)
    atreeviewer/core/model.py                     4    all four landed -- `representations` :689-707
                                                         sorts nothing; `voxel_label` :1304-1312, tie rule :1147-1153
    atreeviewer/core/resource.py                  3    landed -- `default_representation` :326-365 picks by value
    atreeviewer/cli/controller.py                 4    mixed -- ranks published, no `lod_index` in a CLI reply (R1)
    atreeviewer/cli/protocol.py                   1    landed -- verb descriptions :61 and :64 say LOD 0 = finest
    atreeviewer/cli/_fallback.py                  1    landed -- no sort, the rank is the stored place :1269-1289
    atreeviewer/ui/facade.py                      5    landed -- fake ladder :2470-2495, fake default picks by value,
                                                         was dict_rows[0] and entries[0] x2; both answer None now
    atreeviewer/ui/hierarchy_outline.py           1    landed -- menu sorted by `_ladder_sort_key` at `:2171`
    atreeviewer/render/**  (+ shaders)            0    nothing depends on ladder order; one rep is drawn at a time
    tests/test_cli_end_to_end.py                  8    inverted -- `:1355` non-decreasing, `:2773-2774` ends only
    tests/test_static_rules.py                    4    no retired pin -- `:1183-1186` asserts the stored span (R7)
    tests/test_core_format.py                     2    `:1755` now asserts fine to coarse; key rows :96/:111/:139 hold
    tests/test_format_synthetic.py                1    pin moved -- `:420-432` checks the span, `:332-336` is a uv check
    tests/fixtures/synth_assets.py                4    landed -- fine-first level lists at `:294-298` and `:304-307`
                                                         (dev7's 146-159, 244-269); first-entry-as-error is gone
    tests/fixtures/synth_atree.py                 --   dev4 owns -- `order_voxel_chain` :681-699 fixes stored order,
                                                         `chain_evidence` :702-790 records it in the manifest, and
                                                         `descending_chain` :1333/:3109 gives R8's gate a fixture
    tests/selftest.py                             0    keep -- DEMO_LINES use a 1 level node, either direction
    tools/_nvab.py, tools/_nvdata.py              3    closed -- `_nvab.py:196` prints, `_nvdata.py:76` reads (R13)
    docs/FORMAT.md, docs/CONTRACT.md              --   refreshed 2026-12-13; every figure cites `constants.json`

Rendering is the one layer with zero exposure: `render/voxel.py`,
`render/voxel_compute.py`, `render/geometry.py`, `render/renderer.py` and the four
WGSL programs only ever see one representation at a time and use `lod_error` as a
box size (`render/shaders/common.wgsl:75`, `render/renderer.py:1203`,
`render/geometry.py:930`). CONTRACT `:345` forbids culling by `lod_error`, so
there is no automatic LOD pass that could pick a level by rank. Unlike the
`part`/`cluster` rename, this change touches no shader and no uniform name.

--------------------------------------------------------------------------------
## 5. Recommended unified wording

The question the leader asked: after LOD0 = finest, what do "internal nodes show
the coarsest" and "a meshless leaf shows the finest" become?

Answer: **keep the semantics in terms of error magnitude, and use position only to
name and to break ties.** This is also what the producing tool does: the builder's
`AssemblyTreeEncode.cpp` fills `node.lodError` with `getMaxError(...) [* maxScale]`
and `parentMinError` with `getMinError(child)` -- both scan the ladder by value and
never index it. Concretely, the three sentences that should appear in
FORMAT.md 8.1 and in CONTRACT.md, replacing the current pair:

1. Listing (position dependent, and that is the point).
   "AtreeResource.representations(node) returns the node's voxel representations
   in the order the container stores them. In format 4 that order is non-decreasing
   in `lod_error`, so LOD 0 is the finest level and the largest error is last. The
   node's mesh, when it owns one, is appended after every voxel level; the list is
   therefore not monotonic in error, and the last entry is not the finest."

2. Selection (value based, therefore order insensitive -- this is the wording that
   cannot rot).
   "The coarsest representation of a set is the member with the greatest
   `lod_error`; the finest is the member with the least. On a tie at either end,
   the member with the **smallest LOD number**, that is the earliest stored entry
   of the tie group, is the answer; so the finest of a node whose span is 0.0018, 0.0085,
   0.0085 (an illustration, not a file measurement) is LOD 0, and its coarsest is LOD 1.
   `default_representation(node)` returns: for a node that is not a leaf and owns at
   least one voxel, the coarsest voxel; otherwise for a leaf that owns a mesh, that
   mesh; otherwise for a node that owns at least one voxel, the finest voxel;
   otherwise None."

3. Validation (so (1) and (2) can never disagree).
   "A node whose stored voxel span decreases anywhere in `lod_error` is refused at
   read time as a corrupt ladder. Repeated values are legal."

Which formulation is safest, in order:

* Safest: **value based selection plus a read-time direction gate.** With the gate
  in place, "first stored", "smallest error" and "LOD 0" are provably the same
  entry for every non-tied node, so even a leftover positional read is right. This
  is the only combination where forgetting one site cannot produce a wrong picture.
* Middle: value based selection without the gate. Correct forever, but the pick
  list order and the LOD numbers then depend on the file's good behaviour.
* Worst: positional selection (`rows[0]`, `rows[-1]`, `len(reps) - 1`). dev7 counted eleven of
  them in the tree at the snapshot; the safest combination above is the one that landed, so a
  leftover positional read now provably names the right entry for every non-tied node, and the
  exceptions are the sites section 4 still marks open rather than a direction the file lost.

Practical rule for implementers: no `[0]` or `[-1]` on a representation list anywhere in
`atreeviewer/`. The two helpers that own the vocabulary exist as `finest_voxel` and
`coarsest_voxel` at `core/model.py:115` and `:146`, called from `core/resource.py:357` and
`:365`, mirrored for dict rows at `ui/facade.py:997` and `:989`, and copied for the CLI at
`cli/controller.py:548` and `:538` -- three copies of one rule, which is what section 3 asked to freeze:

    finest_voxel(reps)   -> the row with the least lod_error, earliest on a tie
    coarsest_voxel(reps) -> the row with the greatest lod_error, earliest on a tie

One naming note for dev2's `docs/NAMING.md` (commit `17191a1` on `dev/2`, which
routes the question here at its D02 and Q9): "LOD n" is a **rank in the stored
order**, so `RepresentationId` deserves an explicit integer field rather than
leaving the number only inside the label string. That landed halfway: the rank is
published at the UI boundary by `lod_index_of` and `fill_lod_indices`
(`ui/facade.py:lod_index_of` `:895`, `fill_lod_indices` `:921`); 10.83 keeps `lod_index` (0 = finest).
It is still absent from a CLI reply, where only `index` -- the list place that
`pick <number>` resolves -- is published, so the second half of R1 is open.

Answering Q9 directly: **yes, D02's `rank` argument changed meaning in this wave, and
NAMING.md must not keep "coarse-to-fine" as a live claim.** The string format
`"node %d voxel LOD %d (%.4f)"` stays byte-identical (no retired word in it, and
`visual_acceptance.py` does not compare label text), but the integer it prints is now the
stored index, so `LOD 0` is the finest. dev2's D02 wording ("keeps its coarse-to-fine
meaning only until dev7's order ruling lands") is superseded: 10.79 is accepted and
implemented in `core/`, so the sentence NAMING.md should carry is "the printed number is
the node's LOD index, 0 = finest, per CONTRACT 10.79", with the CLI gap named as open.

Two collisions the rename created. dev7 asked for a ruling in NAMING.md rather than a
silent decision in code; the answers are here, and the NAMING.md side is dev8's edit today.

* A11 renamed `RepresentationId.cluster` to `representation_index` and B27 froze the facade
  row keys; both landed. `representation_items` no longer stamps a row with `index`
  (`ui/facade.py:1047-1050` says why: after the flip that key read as the LOD number and is
  not, because the mesh row sits in the same list), while `cli/controller.py:1447-1456`
  documents `index` as the list place `pick <number>` resolves first. A UI row therefore
  carries `representation_index` (a table row id) and `lod_index` (a ladder slot); only a
  CLI reply mixes in the ambiguous `index`. `ui/facade.py:2379` and `:2388` keep `index` for material
  rows, where position is the intended meaning. NAMING.md B27 and Q9 name the canonical key
  per boundary; the CLI half of 10.83 stays open in dev4's file, not the documentation.
* Q6's `pick` resolution order (label, kind, list index, representation index) is a
  semantic list, and 10.79 changed what "list index" selects: `controller.py:1447-1456`
  documents `index` as a position in the stored order, so a recorded `pick 2` from before
  the flip names a different level. Section 3 calls that transcript risk R1: the grammar
  token stays `<index-or-label>`, and 10.83 adds `lod_index` so an old line is audited.

--------------------------------------------------------------------------------
## 6. The rulings this document proposed, accepted as 10.79 to 10.84

The text is dev7's proposal; each block ends with its 2026-12-13 status in `docs/CONTRACT.md`.

**10.79 -- LOD 0 is the finest level.** Format 4 stores a node's voxel span
non-decreasing in `lod_error`. `representations()` returns the stored order with no
sort; `voxel_label` numbers the rank in that order. The mesh is appended last, so
the returned list is not monotonic in error and no consumer may read "the last
entry" as "the finest". FORMAT.md 8.1 and CONTRACT 9.3's order errata are retired.

**10.80 -- Coarsest and finest are named by value, never by position.** A
selection rule over a representation list is stated in terms of `lod_error`, with
"the smallest LOD number on a tie" as the single tie-break. `core/resource.py`'s
`default_representation` and `core/model.py`'s
`HierarchyProjection._build_representatives` must resolve to the same representation on
every node of every fixture, including one whose ladder has >= 2 levels and a repeated
coarsest error. Status: the rule is implemented at `core/model.py:76-133` and
`core/resource.py:343-365`; `write_tie_asset` builds that shape but no test reads it yet.

**10.81 -- No positional read of a representation list survives in `atreeviewer/`.**
`reps[0]`, `reps[-1]` and `index == len(reps) - 1` are banned outside the two named
helpers of 10.80. Status: every stand-in is gone -- `ui/facade.py:default_representation` answers
None at `:884`, `representations` (`:3462`) reports, `representation_items` stopped inventing `index`,
and the last positional read, `_fallback.py`'s sort, is the one R7 item that has since landed.

**10.82 -- A decreasing ladder is corrupt, a tied ladder is not.** The reader
refuses a node span whose `lod_error` decreases anywhere, with the node id, the
byte offset and both values named in one ASCII line. Strict increase is explicitly
not required: 94 of the 1181 multi-level spans on tier A and 1 of 787 on tier B repeat
their coarsest value, and none does on tier C or D (`constants.json`, key `order`), so a
strict gate rejects two of the four shipped files. The mirror is neither looser nor stricter.

**10.83 -- `pick <integer>` is a list index, and the reply names what it chose.**
The grammar keeps the index, which means its target changes with 10.79. Every
`pick` and `representations` reply carries `index`, `lod_error` and the new
`lod_index` (0 = finest) so a recorded session line can be audited after the flip,
and `protocol.py`'s `representations` description says "finest voxel to coarsest,
mesh last". Status: verb prose landed (`cli/protocol.py:61`, `:64`); the CLI keys are open.

**10.84 -- Measurement prose states its end, not its slot.** Every published
comparison that says "coarsest first", "rep 5 is the finest", or "the first three
levels" is re-derived against 10.79 or re-worded to name the `lod_error` it means.
`tools/_nvab.py` and `tools/_nvdata.py` select by `lod_error`, not by list index,
so a rerun measures the level its header claims. Status: prose re-derived here; tools open (R13).

--------------------------------------------------------------------------------
## 7. Cross-check with dev1, and what I could not verify

* `docs/v4_findings.md` was not on `dev/1` when dev7 wrote this, twice
  (`git show dev/1:docs/v4_findings.md` -> path does not exist; `dev/1` still at
  `c04c55f`). Section 0's four findings are therefore independent of dev1's, and
  the two sets agree if and only if dev1 also reports (a) ascending stored
  `lod_error` on all four assets and (b) repeated coarsest values. dev7's estimate of
  how often (b) holds -- "18 to 35 percent of multi-level nodes" -- came from the
  pre-rename bake. The 2026-12-13 re-measure puts it at 94 of 1181 tier A spans (8.0
  percent) and 1 of 787 on tier B, none on tier C or D, and always at the coarse end
  (`constants.json`, keys `ties_coarse_end` and `multi_level_spans`).
* Two other members landed corroboration in the meantime, and neither contradicts
  section 0: dev2's `docs/NAMING.md:182` quotes the same builder comment
  ("fine to coarse: LOD0 is the finest") as an ordering premise for the rename, and
  dev3's `9a0f03b` carries the 168-byte header and the format-3 refusal that section 0
  reproduces against. dev2 explicitly defers the ordering *semantics* to this document
  (its section 7 "out of scope" and Q9), which is what section 5 now answers.
* `docs/CONTRACT.md` was grep-only for dev7 at 518 KB; it is 7063 lines at this read.
  The ruling numbers in sections 3 and 4 are the ones his grep located, and the
  2026-12-13 documentation pass re-read each of them, so those cites are current.
* Whether the builder ever writes a *single* voxel level per leaf is still unconfirmed
  from the builder itself: the four shipped assets show leaves spanning 1 to 9 levels
  (`constants.json` key `max_span`, 9/9/6/6) and internals with exactly one each
  (key `internal_census`). It is not a stable property of the tool: in the archived
  `v3 D` tree the root itself carried a 3-level ladder (0.141160, 0.106056, 0.079681;
  node 0 had children 1 and 248 and no mesh), while `v4 D` gives that root one level.
  Internals-with-a-ladder is therefore a thing a real build produced, which is why
  `write_shape_asset` now generates it as a fixture instead of waiting for the next bake.
* dev7's last open value question is closed: a fixture no longer reads a ladder entry
  for a node's `lod_error`. `tests/fixtures/synth_assets.py:264` and `:368` take
  `max(...)` over the chain's values, which is order independent, and
  `parent_lod_error` is a stand-in constant at `:332` and `:338` rather than a positional
  read. Ownership of `synth_assets.py` is still a leader question, as R12 said, but no
  claim in this document depends on the answer.

## 8. Verdict

The reversal is real and uniform across the four new assets, and it was harmless on its own
only because `representations()` sorted the ladder back to coarse-first. Neither half of
that sentence holds today: the sort is gone from the core reader (`core/model.py:representations`),
so the reversal is live, and the read-time gate plus the value-based helpers of section 5 are
what make it safe. It fails silently in positional reads, not in the tests -- dev7 counted
eleven at the snapshot, and section 4 says which have landed. The cheapest way to keep the
migration safe is still the pair in section 5: name the ends by `lod_error`, and refuse a
decreasing ladder at read time. With both in, a leftover positional read is provably right.

Two sequencing obligations dev7 handed the leader, because they are cross-owner:

1. The fixture ladders flip **before** the read-time gate lands (R12), or the gate
   goes red on every synthetic asset and gets weakened by whoever holds the failure.
   Done: `order_voxel_chain` sorts on write, and the gate is in `container.py:validate_tree` stage 4.
2. `representations()`, both `default_representation` copies, `voxel_label`, the CLI
   degraded copy, the fake tree and the oracle flip in **one** change (R4, R5, R7, R10).
   All seven flipped together, the oracle last (`cli/_fallback.py:representations`), which is why
   the split this obligation warned about is no longer the code item left open here.
   R7 was the fix; FORMAT 9 and CONTRACT 10.79 record it as the degraded half of 8.1.
