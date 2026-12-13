# Order impact: what breaks when LOD0 stops meaning "coarsest"

Prepared by dev7 for the atree v3 -> v4 migration. Scope is the **representation
order reversal only**: the header/instance/`part_index` changes are dev3, dev4,
dev6 and dev8's territory and are named here only where an ordering conclusion
depends on them.

Nothing in `atreeviewer/` was modified. The only files added by this task are
`docs/order_impact.md` (this file) and `tools/_order_scan.py` (a read-only byte
probe). Both live on branch `dev/7`.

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

Results, all four shipped assets plus the archived tier D:

    asset  fmt  nodes  clusters  vci    multi level nodes  asc  desc  ties at coarse end
    A      4    2361   1263      13549  1181               1181 0     416
    B      4    1573   869       8803   787                787  0     318
    C      4    1235   649       6511   618                618  0     264
    D      4    291    177       1504   146                146  0     27
    D      3    291    167       922    147                0    147   (n/a)

Every `payload_size` in the header equals `sum(counts * element_size)` and equals
the decompressed length on all four new assets, so the probe is reading the real
array table and not a coincidence. Four independent conclusions:

1. **The ladder direction flipped.** `v3 D` stores 147 strictly descending
   `lod_error` sequences; `v4 D` stores 146 ascending ones; A, B and C are 100
   percent ascending with zero descending and zero mixed. The probe calls a span
   ascending when no pair decreases, so tied slots count as ascending; the zeros in
   the `desc` column and in the `mixed` / `flat` lines of the full output are the
   load-bearing numbers. The reversal is in the file, as the builder comment says,
   not in our reading of it.
2. **It is non-decreasing, not strictly increasing.** 27 to 416 nodes per asset
   (about 18 to 35 percent) repeat the *coarsest* value in the last two slots, and
   **no** node ever repeats the finest value. Example, `v4 D` node 4, ten levels:

       0.001757, 0.002029, 0.002343, 0.002705, 0.003124,
       0.003607, 0.004165, 0.005820, 0.008521, 0.008521

   Any new corruption gate on the ladder must therefore be **non-decreasing**; a
   strictly-increasing gate rejects a quarter of a real asset. This is a direct
   input to dev3's `container.py` checks and to dev6's mirrored reject list.
3. **The ties are at the end that `default_representation` selects.** "The
   coarsest level" is not a unique cluster on those nodes, so every tie-break we
   keep is an observable choice, not an implementation detail. See section 3, R3.
4. **The old FORMAT.md 8.1 sentence is now false in both directions.** It claimed
   the stored order is coarse to fine *and* that the reader preserves it. The
   first half is what flipped; the second half was never literally true, because
   `representations()` sorts (see section 2).

Shape of the shipped trees, `v4 D` and `v4 C`, measured with the same probe:

    D: 291 nodes = 145 internal + 146 leaf
       internal: every one carries exactly 1 voxel level, 0 carry >= 2
       leaf    : every one carries >= 1 voxel level AND a mesh cluster
    C: 1235 nodes = 617 internal + 618 leaf, same distribution (leaf max 10 levels)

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
(`core/resource.py:822`, `cli/controller.py:1005` only copy it into summaries), and
nothing branches on `parent_lod_error`.

That last point is worth carrying into section 5: the tool that *writes* these
files names its ladder ends by value, not by position. Positional reads on our
side are the deviation.

--------------------------------------------------------------------------------
## 1. Three different "orders" are being conflated

The repository currently uses one word for three things, which is why this change
is easy to get wrong. Naming them is most of the fix.

    stored index   the position of a cluster inside
                   voxel_cluster_indices[voxel_index_offset .. +count)
                   v3: coarse -> fine.   v4: fine -> coarse.
    error rank     the position after sorting by lod_error magnitude
                   descending (0 = biggest error = coarsest)
                   this is what representations() returns TODAY, whatever the file says
    label number   the integer in "node %d voxel LOD %d (%.4f)"
                   today = error rank, i.e. LOD 0 = coarsest

The user's decision is: **stop sorting, publish the stored index, and let LOD 0
be the finest.** So after the change `stored index == label number` and
`error rank` is no longer computed anywhere. Getting that into every consumer at
once is the whole task; half-migrating is what produces a picture that is wrong
but quiet.

--------------------------------------------------------------------------------
## 2. Why the reversal does not fail on its own today

`atreeviewer/core/model.py:463` `representations()` ends with

    order = np.argsort(-errors, kind="stable")     # model.py:480

so it **re-imposes coarse -> fine no matter what the file stores**. The v4
container migration alone (dev3, already committed as `9a0f03b` on `dev/3`)
therefore does not visibly change the viewer at all: the sort silently absorbs the
reversal, and the labels keep saying LOD 0 = coarsest.

That is the single most important structural fact in this document.

* Nothing will break loudly when dev3's change lands. `test_cli_end_to_end.py:2446`
  and `:1135` assert descending `lod_error` on the *output of the sort*, so they
  stay green; they would only go red if the sort is removed.
* The moment we honour the user's decision (return stored order), every one of
  those assertions flips meaning, and the flip is a **semantic relabel**, not a
  crash. Code that reads `reps[0]` will keep running and start drawing the wrong
  level.
* Corollary: the reversal must be landed as one reviewed change across
  `representations()`, `default_representation()`, `voxel_label()`, the CLI
  degraded copy, the oracle, the fixtures and the tests. Landing it "file first,
  consumers later" leaves the viewer confidently wrong with a green suite.

There is also no gate anywhere that a mis-ordered ladder trips. Grepping
`monoton|strictly` in `atreeviewer/core/` finds only the *brick* vertex-offset
rule (`core/resource.py:563`, `:574`). A file whose per-node chain is neither
direction today reads as fine and gets silently re-sorted. Recommendation R8
below adds that gate.

--------------------------------------------------------------------------------
## 3. Impact list, ordered by risk

Severity = (how likely to be hit) x (whether it fails loudly). "Silent" means the
wrong level is drawn, or the wrong tick appears, with no exception and no red
test.

### R1. `pick <integer>` changes target silently -- CLI grammar
`cli/controller.py:1175`, reached from `_match_representation`
(`:1132`), documented at `cli/protocol.py:46` and `:43`.

    if 0 <= number < len(reps):
        match = reps[number]           # index branch wins
    else: ... cluster id fallback

* Current assumption: `reps` is coarse -> fine, so `pick 11 0` is node 11's
  coarsest proxy and `pick 11 5` a mid level.
* After the change: the same line selects from the opposite end. The mesh keeps
  its slot only by luck (it is still appended last).
* Failure mode: **fully silent.** An integer is in range before and after, so no
  error is possible. Every recorded repro, acceptance note, bug report and shell
  history that says `pick N k` now means a different level.
* Fix: keep index semantics (they are the documented grammar) but make the index
  visible in the reply. `representations()` already emits `"index"`
  (`controller.py:1040`) and `"lod_error"`, and `choose()` already echoes both, so
  the machine evidence exists; what must change is the *human* documentation: the
  verb description `"representations of one node, coarse voxel to mesh"`
  (`protocol.py:43`) must read `"finest voxel to coarsest, mesh last"`, and the
  help/selftest narrative for `pick` should say the list is LOD0=finest.

### R2. `node_summary` becomes internally contradictory -- two keys, two directions
`core/resource.py:789-832`.

    "voxel_clusters": voxels,                     # :818  node_voxel_clusters -> STORED order
    "representation_labels": [rep.label ...],     # :829  representations()    -> SORTED order

* Current assumption: stored == sorted, which v3 guarantees. The docstring at
  `:793-796` states the labels are "coarse to fine with the mesh last".
* After the change: if only `representations()` is switched, the two agree again;
  if the sort is removed but the caller ordering assumption elsewhere is not, the
  same dict reports `voxel_clusters` fine -> coarse while `representation_labels`
  stays coarse -> fine. A reader that zips them (the natural thing to do, and what
  `node_voxel_clusters` invites) pairs LOD 0 with the coarsest cluster.
* Failure mode: **silent**, and it is in the payload both the UI inspector and the
  CLI `describe` render.
* Fix: make `node_voxel_clusters` the single source of the ladder order and have
  `representations()` consume it verbatim (it already calls it at `model.py:475`),
  so both keys come from one place. Then update the docstring to "LOD 0 is the
  finest level" and add a summary assertion to a test.

### R3. The coarsest level is not unique; the tie-break must be decided, not inherited
`core/model.py:480` (stable sort), `core/model.py:901-950`
(`_build_representatives`, `err > coarse_err` at `:928` and `err <= fine_err` at
`:933`), `core/resource.py:344` and `:348`.

* Current assumption, stated at `model.py:911-913`: "the coarsest is the *first*
  stored entry among the maximum errors and the finest the *last* among the minimum
  ones". Both tie-breaks are expressed against the **stored** order, which flipped.
* After the change: two things move. "First stored among the maxima" is now the tie
  member closest to the *fine* end, and the finest rule inverts outright, because
  "last stored among the minima" was the old tail of the list and is the old tail
  of a tie group that no longer sits at the end. Since 27 to 416 nodes per asset
  repeat their coarsest value, `default_representation` changes cluster on that
  fraction of nodes once an internal node carries a multi-level ladder. It cannot
  be observed on the shipped assets, where every internal node has exactly one
  level, which is what makes it a latent rather than an immediate defect.
* Failure mode: **silent** and asset-dependent; the batch path
  (`rep_cluster`) and the per-node path (`default_representation`) can pick
  different members of a tie if one is updated and the other is not.
* Fix: state the tie-break in one sentence and make both implementations use it.
  Recommended wording: "among representations with equal `lod_error`, the one with
  the smaller LOD number (the earlier stored entry) wins" -- one rule for both ends,
  which replaces the asymmetric pair the code carries today (`>` for coarsest, `<=`
  for finest, so the finest tie currently takes the *later* entry). Positional
  `rows[0]` / `rows[-1]` must disappear from both, see R4.

### R4. `default_representation` is implemented twice, and the two copies have opposite robustness
`core/resource.py:329-348` (positional) versus `core/model.py:901-950` (value
based), both feeding the same UI bundle keys
(`ui/facade.py:1016`, `:1064`, `:1316-1317`; consumed at
`ui/hierarchy_outline.py:338-339`, `:509-510`, `:832-840`).

* `resource.default_representation` answers branch one with `reps[0]` (`:344`) and
  branch three with `reps[-1]` (`:348`). Both are pure position.
* `HierarchyProjection._build_representatives` answers the same two questions by
  scanning values (`coarse_err` / `fine_err`), so it stays correct untouched.
* After the change, if only the positional copy is fixed, the outliner badge and
  the tick in the representation menu (`representation_ref`, outline `:832`)
  disagree with what `pick` restores, node by node, with nothing raising.
* Fix: delete the positional branches. `default_representation` should ask the
  projection for `rep_cluster[row]`, or both should call one shared helper (R7).
  CONTRACT 10.2 already says one facade owns the rule; today two implementations
  of it live in `core/`.

### R5. The CLI's degraded copy of the rule hard-codes the old ends
`cli/controller.py:1086-1130`, comment `:1118-1121`, code `:1125` `reps[0]`,
`:1129` `reps[-1]`; plus `:1152-1154` `return reps[-1]` inside
`_match_representation` when no default row matches.

* The comment states the invariant out loud: "representations() arrives in
  descending lod_error order, so reps[0] is the coarsest level and reps[-1] the
  finest". It is the only place the assumption is written down for the CLI.
* `tests/test_static_rules.py:1034-1076` compares this copy against the owner's
  answer node by node, so **this one fails loudly** whenever the two disagree --
  provided the fixture actually exercises a branch where they differ. It does not:
  on both the shipped and synthetic trees a leaf has a mesh (branch two, which is
  kind based and order insensitive) and an internal node has one level (R12's
  measurement). The parity test can therefore pass while both copies are wrong in
  opposite directions.
* Fix: same helper as R4, and extend the parity fixture with a meshless leaf whose
  ladder has >= 2 levels and a duplicated coarsest error, which is the only shape
  that can actually distinguish the two ends.

### R6. `representations()` itself: the sort, the rank, and the docstring
`core/model.py:463-497`; docstring `:465-472`; `voxel_label` `:1065-1068` with its
"Coarse to fine rank" doc at `:1067`; call site `:488`.

* Fix: drop `np.argsort`, iterate `clusters` directly, and keep
  `enumerate(clusters)` as the rank source so LOD 0 is the first stored entry =
  the finest. Reword the two docstrings. The mesh append stays last, which means
  the list is deliberately **not** monotonic in error any more: fine -> coarse,
  then the exact mesh at 0.0. That must be written down (R9), because "the last
  entry is the finest" was true for two reasons before and is true for neither now.
* Failure mode if missed: total relabel, silent.

### R7. The oracle already agrees with the *new* semantics, so the double implementation splits
`cli/_fallback.py:653-680`.

    for order, cluster in enumerate(clusters):        # stored position, no sort
        "label": "node %d voxel LOD %d (%.4f)" % (node, order, lod)

* `_fallback.py` never sorts. On v3 files it coincided with `model.py`; on v4
  files it returns fine -> coarse while the product returns coarse -> fine. Since
  dev3's commit is on `dev/3`, the moment both land the two readers disagree on
  every multi-level node's labels and indices, and `FallbackParityTest`
  (`tests/test_cli_end_to_end.py` ASSET_ASSERTION_SITES row 1) is the only thing
  that can notice -- see R5 for why it may not.
* Fix: dev6 must be told the decision explicitly (it changes the oracle's label
  text, not just its byte layout), and this file must not be "fixed" to match the
  product, which is what the cross-check exists to prevent. Both should be derived
  from `docs/FORMAT.md` 8.1 only.

### R8. No reader refuses a mis-ordered ladder
`core/container.py` has no ladder check at all (it is a byte reader); the
semantic checks live in `core/model.py:340-432` (`_fill_voxel_space`) and
`core/resource.py:620-670`.

* Failure mode: nothing fails; the sort hides it today and the stored order lies
  about it tomorrow.
* Fix: add one validation, phrased so it is cheap and vectorised: for each node
  span, `diff(lod_error[span]) >= 0` (non-decreasing, ties allowed) and
  `lod_error > 0` for every voxel entry. Mirror it in `_fallback.py` per dev6's
  "no looser than the product" rule. Report the node, the offset and both offending
  values in the message, single line ASCII.
* Do **not** phrase it as strictly increasing: 416 of 1181 multi-level nodes on
  tier A would be rejected (section 0, finding 2).

### R9. UI text, menus and the pick list order
`ui/hierarchy_outline.py:2067-2110` (`build_representation_menu`), via
`representations_of` `:1850` -> `facade.representation_items` `:790-812`.

* The menu lists rows in list order with no sort of its own, so it flips with R6.
  A person who reads top to bottom currently sees "coarsest ... finest, mesh";
  after the change the top entry is LOD 0 = finest.
* `facade.py:810-811` assigns `row.setdefault("index", position)`, which is the same index the
  CLI `pick` resolves (R1) -- consistent, good.
* `ui/facade.py:787-789` `dict_rows[0]` is the last-resort default when the
  session reports no `default_representation`. Today that is the coarsest proxy;
  after the change it is the finest, i.e. the most expensive geometry, drawn for
  every node of a session that cannot answer the question. Silent.
* `ui/facade.py:3018` and `:3022` `entries[0]` in `ControllerBridge` have the same
  problem in the opposite direction (a stand-in that used to be the cheapest proxy
  becomes the finest).
* Fix: none of these three should hold an opinion. They should report "the session
  did not answer" and draw nothing, exactly as CONTRACT 10.71 requires for values
  the asset never stated. If a stand-in must exist, take the mesh row when present,
  else `None`.
* The badge text itself is cluster based (`hierarchy_outline.py:368-372`:
  `"vox {cluster}"`, `"mesh {cluster}"`), so it is order insensitive.

### R10. The in-process fake tree teaches the old rule to the UI tests
`ui/facade.py:2070-2100` (`FakeController._voxel_reps`, comment `:2077-2082`,
`for rank in range(levels)` with a falling error at `:2084-2085`),
`ui/facade.py:2251-2270` (`FakeController.default_representation`, `rows[0]` at
`:2266`, `rows[-1]` at `:2270`), plus `:2057` ("Internal BVH nodes get a coarser
proxy LOD than their children").

* The comment is the clearest statement of the hazard in the repository: "Read the
  other way round, every consumer that trusts section 3 -- including
  `default_representation` below -- takes the list end for the finest level and
  draws the coarsest one."
* This fake is what `tests/test_ui_docks.py` and `tests/test_ui_app.py` run
  against, so if it is left coarse-first the UI suite will green-light a UI built
  on the retired rule.
* Fix: flip the fake to fine-first with the same non-decreasing error sequence, and
  flip `default_representation` at the same time. Also worth mirroring R8's tie
  shape here (one duplicated coarsest value), because the real assets have it.

### R11. Tests that assert the retired direction, or that will pass for the wrong reason
Full list in section 4. Two deserve a call-out here.

* Loud, must be inverted rather than deleted:
  `tests/test_cli_end_to_end.py:1135`, `:2446`,
  `tests/test_static_rules.py:1126`, `tests/test_core_format.py:1302-1311`,
  `tests/test_format_synthetic.py:366-375`.
* **Quiet and now meaningless**: `tests/test_cli_end_to_end.py:2466-2467` asserts
  `reps[-1]["kind"] == "mesh"` and `reps[0]["kind"] == "voxel"`. Both hold under
  either direction, so that check stops proving anything about order. Also
  `:2447` `assertEqual(levels, [int(rep.cluster) for rep in reps if ...])` compares
  a list to a recomputation of itself -- it is a tautology, not a guard, and someone
  will later read it as coverage.

### R12. Every fixture in the repository writes a **descending** span, so the new gate is red for the wrong reason
`tests/fixtures/synth_assets.py:146-159` builds `branch_levels = [1.0, 0.25, 0.125]`
and `leaf_levels = [0.4, 0.2]`, and every consumer passes them coarse-first:
`:151`, `:160`, `:190-192`, `:250`, `:268-269`;
`tests/test_core_format.py:252`, `:306`, `:337`, `:345`;
`tests/test_channels_synthetic.py:160`, `:184`, `:229`, and its positional
expectations at `:286-306`.

* Current assumption: the writer may emit any order, because the reader sorts it
  back. Nothing in the corpus has ever had to store the ladder the way v4 does.
* Measured, not inferred: `py tools/_order_scan.py --v3
  cache/selftest/synth/default_lz4.atree cache/selftest/synth/torture_lz4.atree`
  reports 3 of 3 and 2 of 2 multi-level nodes **descending**, with zero nodes whose
  coarsest or finest value is duplicated, and zero internal nodes carrying more than
  one level. So the corpus as it stands exercises none of the three risky shapes: no
  internal ladder (branch one is vacuous), no tie (R3 cannot be observed), no
  multi-level meshless leaf (branch three is unreachable). The whole fixture corpus
  therefore passes any implementation of the default rule.
* Note the writer's own docstring already contradicts it:
  `tests/fixtures/synth_atree.py:18` advertises "part space voxel level chains with
  **increasing** `lod_error`", which is the v4 rule, while every call site passes a
  decreasing list. Whoever flips the fixtures is making the code match a promise that
  was already written down, not inventing a new one.
* Consequence for R8: a non-decreasing gate added to `container.py` /
  `_fallback.py` rejects **all** synthetic assets the moment it lands, and the
  failure looks like a bug in the gate rather than in the fixtures. `add_part` in
  `tests/fixtures/synth_atree.py:454` takes the list verbatim and writes it
  verbatim at `:716`, so the order is the caller's, not the builder's.
* Consequence for the tests: `tests/test_core_format.py:341` builds an
  `empty_leaf` with no mesh, which is the only node in the corpus that exercises
  branch three of `default_representation`, i.e. the one positional read that flips
  end for end. Flip the fixture ladders and that node starts testing the right
  thing for the first time.
* Failure mode: loud, but mis-attributed. Recommended landing order: dev4's fixture
  writer first (span emitted fine -> coarse), then the gate, then the consumers.
  Alternatively the gate reports and does not raise for one wave, but that is a
  ruling for the leader, not a local decision.

### R13. Documentation and measurement narrative that is stated as "coarse first"
`docs/FORMAT.md` 8.1 (`:442-460`), the node table row at `:113` ("ordered coarse
to fine"), `:105` ("`lod_error` | error of the node's coarsest voxel level" -- the
value claim survives, the implied ladder position does not), the reject list at
`:431` and `:447`; `docs/CONTRACT.md` `:180` (API sketch comment), `:720-722`
(ruling 9.3 errata), `:741-742` (section 9.5), `:345` (LOD is manual -- survives),
and the measurement prose that reports a ladder "coarsest first" by position:
`:4279-4280` ("`rep 5` is the finest voxel level and `rep 3` the fifth coarsest of
six"), `:4579`, `:4806`, `:4809`, `:4952`, `:5036`. Owner is dev8 for FORMAT.md and
the leader for CONTRACT.md; `tools/_nvab.py:178-190` and `tools/_nvdata.py:5,62-73`
iterate the ladder in list order and print it as if it were coarse-first.

Risk: the numbers in those rulings stay correct, only the reading direction flips,
so a stale sentence silently inverts a published measurement. `tools/_nvab.py` is
worse than stale prose: it addresses representations by list index throughout
(`by_index[int(r["index"])]` at `:237`, `rep_index` at `:300`, `mesh[0]["index"]` at
`:241` and `:247`), and CONTRACT 10.58's pixel table is published as "`rep 5` is the
finest voxel level and `rep 3` the fifth coarsest of six" (`:4279-4280`). Re-running
the tool after the flip renders different levels under the same `rep N` column
heading, so the comparison silently becomes a different experiment. Either re-derive
those tables or switch the tool to select by `lod_error`.

--------------------------------------------------------------------------------
## 4. Per-file inventory

Counts are order-dependent sites found by reading, not raw grep hits.
`cache/` is gitignored scratch from earlier waves and is excluded deliberately.

    file                                        sites  kind
    atreeviewer/core/model.py                     4    representations sort+doc, node_voxel_clusters
                                                         doc, voxel_label doc, _build_representatives tie
    atreeviewer/core/resource.py                  3    default_representation x2 ends, node_summary doc+keys
    atreeviewer/cli/controller.py                 4    degraded ends, selected fallback, reps[-1] in match, doc
    atreeviewer/cli/protocol.py                   1    "coarse voxel to mesh" verb description
    atreeviewer/cli/_fallback.py                  1    label rank from stored position (dev6 owns the file)
    atreeviewer/ui/facade.py                      5    fake ladder, fake default ends, dict_rows[0],
                                                         entries[0] x2
    atreeviewer/ui/hierarchy_outline.py           1    menu order is transitive; no own assumption
    atreeviewer/render/**  (+ shaders)            0    nothing depends on ladder order
    tests/test_cli_end_to_end.py                  8    1135, 1201-1214, 1228-1235, 2446-2447, 2464-2466, 3108
    tests/test_static_rules.py                    4    1034-1076 parity, 1112-1127
    tests/test_core_format.py                     2    1302-1311, 96/111/139 key sets survive
    tests/test_format_synthetic.py                1    366-375 fixture ladder
    tests/fixtures/synth_assets.py                4    123 and 204 (first cluster taken as the node error),
                                                         146-159 and 244-269 (descending ladders)
    tests/fixtures/synth_atree.py                 --   dev4 owns; :18 promises increasing while every
                                                         caller passes decreasing; :716 writes the caller's
                                                         order verbatim, so the fix is at the call sites
    tests/selftest.py                             0    DEMO_LINES use a 1 level node, survives either way
    tools/_nvab.py, tools/_nvdata.py              3    index addressed reps, printed as coarse first
    docs/FORMAT.md, docs/CONTRACT.md              --   dev8 / leader

Rendering is the one layer with zero exposure: `render/voxel.py`,
`render/voxel_compute.py`, `render/geometry.py`, `render/renderer.py` and the four
WGSL programs only ever see one cluster at a time and use `lod_error` as a box
size (`render/shaders/common.wgsl:66`, `render/renderer.py:1203`,
`render/geometry.py:884`). CONTRACT `:345` forbids culling by `lod_error`, so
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
   of the tie group, is the answer; so the finest of a node whose span is 0.0018,
   0.0085, 0.0085 is LOD 0, and its coarsest is LOD 1, not LOD 2.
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
* Worst: positional selection (`rows[0]`, `rows[-1]`, `len(reps) - 1`), which is
  what the tree contains today. It is correct exactly as long as the file keeps its
  direction, and it fails quietly the day it does -- which is precisely the failure
  we are analysing.

Practical rule for implementers: after this change there must be no `[0]` or
`[-1]` on a representation list anywhere in `atreeviewer/`. Two helpers should own
the vocabulary so no caller needs an index:

    finest_voxel(reps)   -> the row with the least lod_error, earliest on a tie
    coarsest_voxel(reps) -> the row with the greatest lod_error, earliest on a tie

and `default_representation` should be the only caller.

One naming note for dev2's `docs/NAMING.md` (commit `17191a1` on `dev/2`, which
routes the question here at its D02 and Q9): "LOD n" is a **rank in the stored
order**, so `RepresentationId` deserves an explicit integer field rather than
leaving the number only inside the label string. Today the rank exists nowhere
except the label and the list position, which is why nine sites read the position
to recover it. Suggested key name: `lod_index` (0 = finest), added to the
representation row so the CLI JSON, the menu and the `pick` index argument all
carry one agreed number instead of three implicit ones.

Answering Q9 directly: **yes, D02's `rank` argument changes meaning in this wave,
and NAMING.md should say so in one sentence rather than keep "coarse-to-fine" as a
live claim.** The string format `"node %d voxel LOD %d (%.4f)"` stays byte-identical
(no retired word in it, and `visual_acceptance.py` does not compare label text), but
the integer it prints becomes the stored index, so `LOD 0` becomes the finest. dev2's
D02 wording ("keeps its coarse-to-fine meaning only until dev7's order ruling lands")
can be replaced by "the printed number is the node's LOD index, 0 = finest, per
CONTRACT 10.79" once the leader accepts 10.79.

Two collisions the rename wave creates, which need a decision in NAMING.md and not
silently in code:

* A11 renames `RepresentationId.cluster` to `representation_index`, and B27 freezes
  the facade row keys as `("node","representation_index","kind","label","lod_error",
  "is_voxel","space")`. Separately, `ui/facade.py:810` already writes a row key
  literally called `index`, meaning **position in that node's pick list** -- the same
  integer that `pick <n>` consumes (R1). After the rename a reader will see
  `representation_index` (a table row id, e.g. 21) and `index` (a ladder slot, e.g. 9)
  in one dict with nothing to distinguish them. My 10.83 asks for `lod_index` to be
  that ladder slot *named unambiguously*; if dev2 adopts that spelling, `index` should
  be retired from the row in the same pass, because it is the ambiguous one.
* Q6's `pick` resolution order (label, kind, list index, representation index) is a
  semantic list, and 10.79 changes what "list index" selects. The grammar token can
  stay `<index-or-label>` per dev2's proposal, but the prose must state that the bare
  number is a position in the *newest* order, or a recorded `pick 2` from before the
  flip silently means a different level (R1).

--------------------------------------------------------------------------------
## 6. Proposed new CONTRACT.md rulings (numbering continues from 10.78)

Only the ones worth freezing; the leader can merge or drop.

**10.79 -- LOD 0 is the finest level.** Format 4 stores a node's voxel span
non-decreasing in `lod_error`. `representations()` returns the stored order with no
sort; `voxel_label` numbers the rank in that order. The mesh is appended last, so
the returned list is not monotonic in error and no consumer may read "the last
entry" as "the finest". FORMAT.md 8.1 and CONTRACT 9.3's order errata are retired.

**10.80 -- Coarsest and finest are named by value, never by position.** A
selection rule over a representation list is stated in terms of `lod_error`, with
"the smallest LOD number on a tie" as the single tie-break. `core/resource.py`'s
`default_representation` and `core/model.py`'s
`HierarchyProjection._build_representatives` must resolve to the same cluster on
every node of every fixture, including a fixture whose ladder has >= 2 levels and a
repeated coarsest error; the existing parity test does not cover that shape and is
extended rather than duplicated.

**10.81 -- No positional read of a representation list survives in `atreeviewer/`.**
`reps[0]`, `reps[-1]` and `index == len(reps) - 1` are banned outside the two named
helpers of 10.80. The stand-in defaults in `ui/facade.py:787`, `:3018` and `:3022`
are replaced by "the session did not answer", per 10.71, not by the other end of
the list.

**10.82 -- A decreasing ladder is corrupt, a tied ladder is not.** The reader
refuses a node span whose `lod_error` decreases anywhere, with the node id, the
byte offset and both values named in one ASCII line. Strict increase is explicitly
not required: 416 of 1181 multi-level nodes on tier A, and 27 of 146 on tier D,
repeat their coarsest value, so a strict gate would reject the shipped assets. The
`_fallback.py` mirror must not be looser, and must not be stricter either.

**10.83 -- `pick <integer>` is a list index, and the reply names what it chose.**
The grammar keeps the index, which means its target changes with 10.79. Every
`pick` and `representations` reply carries `index`, `lod_error` and the new
`lod_index` (0 = finest) so a recorded session line can be audited after the flip,
and `protocol.py`'s `representations` description says "finest voxel to coarsest,
mesh last".

**10.84 -- Measurement prose states its end, not its slot.** Every published
comparison that says "coarsest first", "rep 5 is the finest", or "the first three
levels" is re-derived against 10.79 or re-worded to name the `lod_error` it means.
`tools/_nvab.py` and `tools/_nvdata.py` select by `lod_error`, not by list index,
so a rerun after the migration measures the level its table header claims.

--------------------------------------------------------------------------------
## 7. Cross-check with dev1, and what I could not verify

* `docs/v4_findings.md` was not on `dev/1` when this document was written, twice
  (`git show dev/1:docs/v4_findings.md` -> path does not exist; `dev/1` still at
  `c04c55f`). Section 0's four findings are therefore independent of dev1's, and
  the two sets agree if and only if dev1 also reports (a) ascending stored
  `lod_error` on all four assets and (b) repeated coarsest values. If dev1 reports
  strictly increasing ladders, the difference is that ties are present on 18 to 35
  percent of multi-level nodes and only at the coarse end -- please re-run
  `py tools/_order_scan.py` rather than re-deriving by eye, because that tie is the
  one that changes `default_representation`.
* Two other members landed corroboration in the meantime, and neither contradicts
  section 0: dev2's `docs/NAMING.md:116` quotes the same builder comment
  ("fine to coarse: LOD0 is the finest") as an ordering premise for the rename, and
  dev3's `9a0f03b` carries the 168-byte header and the format-3 refusal that section 0
  reproduces against. dev2 explicitly defers the ordering *semantics* to this document
  (its section 7 "out of scope" and Q9), which is what section 5 now answers.
* I did not open `docs/CONTRACT.md` beyond grep (518 KB). The ruling numbers in
  section 3 and 4 are the ones my grep located; there may be further positional
  claims in the phase narratives that I did not read.
* Whether the builder ever writes a *single* voxel level per leaf is unconfirmed by
  me: all four assets show leaves with 1..12 levels and internals with exactly one.
  But it is not a stable property of the builder: in the archived `v3 D` tree the
  **root itself carries a 3-level ladder** (0.141160, 0.106056, 0.079681; node 0 has
  children 1 and 248 and no mesh), while in `v4 D` the same root has exactly one level
  (0.072558). Internals-with-a-ladder is therefore a thing a real generation of the
  tool produced, not a hypothetical. It turns R4, R5 and R10 from latent into live for
  any future build, which is the argument for fixing them now instead of leaving them.
* `tests/fixtures/synth_assets.py:123` derives a synthetic node's `lod_error` from
  `voxel_clusters[0]`, i.e. it encodes coarse-first into the fixture's *values*, not
  only into its order. Fixtures whose node `lod_error` is meant to be the coarsest
  must take the last entry after the flip, or take `max(...)` and stop depending on
  order. dev4 owns `synth_atree.py`; `synth_assets.py` is not in anyone's exclusive
  list, so it needs an owner before wave two.

## 8. Verdict

The reversal is real, uniform across all four new assets, and harmless on its own,
because `representations()` sorts the ladder back to coarse-first. It becomes
dangerous exactly when we implement the user's decision, and it fails silently in the
eleven positional sites of section 3, not in the tests. The cheapest way to make the
whole migration safe is the pair in section 5: name the ends by `lod_error`, and
refuse a decreasing ladder at read time. With both in, every remaining positional read
in the tree is provably equivalent to the value based one, and the suite stops
depending on a direction the file no longer has.

Two sequencing obligations the leader has to schedule, because they are cross-owner:

1. The fixture ladders flip **before** the read-time gate lands (R12), or the gate
   goes red on every synthetic asset and gets weakened by whoever is holding the
   failure. That is dev4's file plus the call sites inside `tests/`.
2. `representations()`, both `default_representation` copies, `voxel_label`, the CLI
   degraded copy, the fake tree and the oracle flip in **one** change (R4, R5, R7,
   R10). Splitting them across waves leaves the product and its cross-check reading
   the same file in opposite directions, which is the failure the double implementation
   exists to catch and currently cannot.
