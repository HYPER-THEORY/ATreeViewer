# Round 7 / dev-4-w8 -- the three round-5 probes run from a checkout, and what they now say

Owner: dev4. Base: `main @ 4082ce3`. Branch: `dev/4-w8`, commits `330cfc5` (goal 1), `9a378e7`
(goal 2), `7ad958f` + `51cf278` (goal 3).

Three things live here, in the order the brief asked for them: why the static suite was red and what
was changed to make it green without touching the rule; the item-by-item comparison of the old probe
output against the new; and the node-shape gap that goal 3 turned from a sentence into an assertion.

## 1. Goal 1 -- the offenders, the rule, and the fix

`tests/test_static_checks.py::test_no_machine_absolute_paths` was failing on three of my round-5 files.
The rule itself is right and is untouched; `git diff 4082ce3..HEAD -- tests/test_static_checks.py` is
empty. It scans `(".py", ".wgsl", ".toml", ".txt")` for the markers `C:/Users/`, `D:/Users/`,
`HOME=/` after normalising backslashes, skipping lines whose stripped form starts with `#`
(tests/test_static_checks.py:440-451). Two consequences of that shape drove the fix:

* a `.txt` evidence file is scanned, so a probe must not print a machine path into its own tracked
  output, and
* only comment lines are exempt, so a docstring line carrying `C:/Users/...` is a violation too.

What the base tree held (each line quoted from `git show 4082ce3:...`):

| file | line | what it was |
|---|---|---|
| `docs/review/w5_dev4_range_law.py` | 24 | `ASSETS = pathlib.Path("C:/Users/.../assets/yoshino_cherry_01")` |
| `docs/review/w5_dev4_shape_gap.py` | 25 | the same assignment |
| `docs/review/w5_dev4_replica_stability.py` | (source) | not an offender -- its `.py` was clean |
| `docs/review/w5_dev4_replica_stability.txt` | 13 | `scratch kept under C:/Users/.../cache/selftest/dev4_w6_stability` |

The `.txt` line was printed by the probe, so the file had to be re-run after the printer changed, not
hand-edited. The three scripts also shared a second, quieter breakage the brief did not name: they
computed `ROOT = HERE.parent` from `docs/review`, which is `docs`, so their `sys.path` inserts
(`ROOT / "tests" / "fixtures"`) pointed at a directory that does not exist and the `synth_assets`
import only succeeded when the process happened to be started from the repo root. Verified against the
base shape:

```
base ROOT        = docs
base fixture path exists = False
```

The fix is one shared module rather than three copies of the same three lines. `w5_dev4_census.py`
now derives the root from its own file (`os.path.dirname` three times, i.e. the repository root that
contains `docs/`) and publishes:

* `assets_dir(explicit)` -- delegates to `synth_atree.assets_dir`, so the order is explicit argument,
  then `ATREEVIEWER_ASSETS`, then the package default, then an up-walk for `assets/yoshino_cherry_01`;
* `scratch_dir()` -- `ROOT/cache/selftest`, created on demand;
* `relative(path)` -- `os.path.relpath` against `ROOT` with backslashes folded to `/`, which is what
  keeps the printed evidence portable;
* `replica_path(tag)` -- the fixture replica through `write_bake_asset(compress=False,
  **bake_evidence_kwargs(tag))`, so no probe invents its own plan.

Each probe takes `--assets DIR` and prints `probe:`/`assets:` (and `scratch:` where it writes) before
its tables, so an output file names its inputs without naming a machine. `w5_dev4_range_law.py` grew a
bounds check on the representation record it unpacks; `w5_dev4_replica_stability.py` keeps its scratch
under `cache/selftest/dev4_w6_stability` and says so relatively.

No rule was widened. Nothing under `tests/` other than my own two files was touched by goal 1.

## 2. Goal 2 -- old output against new, item by item

All three were re-run twice on this branch; the runs are byte-identical to each other and to the
tracked files (`diff` clean). Two ways of locating the assets were used, with the same result:

```
$ py -X utf8 docs/review/w5_dev4_range_law.py            # up-walk finds the assets
$ ATREEVIEWER_ASSETS=".../assets/yoshino_cherry_01" py -X utf8 docs/review/w5_dev4_range_law.py
... range: IDENTICAL  shape: IDENTICAL  stability: IDENTICAL  ladder: IDENTICAL
```

### 2.1 `w5_dev4_range_law.txt`

| tier | side | old `hist` / `sum(num)` / `table` | new | verdict |
|---|---|---|---|---|
| A | real | `{2: 1236}` / 2472 / 2472 | same | unchanged |
| B | real | `{2: 842}` / 1684 / 1684 | same | unchanged |
| C | real | `{2: 637}` / 1274 / 1274 | same | unchanged |
| D | real | `{2: 165}` / 330 / 330 | same | unchanged |
| A | replica | `{1: 1206, 2: 30}` / 1266 / 1266 | `{2: 1236}` / 2472 / 2472 | moved, expected |
| B | replica | `{1: 812, 2: 30}` / 872 / 872 | `{2: 842}` / 1684 / 1684 | moved, expected |
| C | replica | `{1: 626, 2: 11}` / 648 / 648 | `{2: 637}` / 1274 / 1274 | moved, expected |
| D | replica | `{1: 154, 2: 11}` / 176 / 176 | `{2: 165}` / 330 / 330 | moved, expected |

The real half is identical in every column: `rows`, the histogram, `sum(num)`, `table`,
`contiguous=yes`. The replica half is now equal to the real half row for row, which is exactly what
the round-6 fixture change (`main@4082ce3`, `SHIPPED_RANGE_COUNT = 2` in `synth_assets.py`) was for.
The old replica numbers are the ones quoted in `docs/review/w6_fixture_shape.md` sections 2 and 3 and
in `tests/test_fixture_shape.py`'s module docstring as the before state, so no evidence was replaced --
both states are recorded.

Note the field: `hist` here is `num_material_ranges` per **representation row** (docs/FORMAT.md 5, the
64 byte representation record, offsets 12 and 16). It is not `voxel_index_count` per node. Section 3
below.

### 2.2 `w5_dev4_shape_gap.txt`

The twelve header counts plus the four derived payload totals, per tier. Real columns are identical
old to new in all four tiers; every replica column that the range law touches moves, and the fields
the law does not touch do not.

Tier A, full row list (B, C and D move the same way; their figures are in the tracked file):

| slot | real old | real new | replica old | replica new | verdict |
|---|---|---|---|---|---|
| material_names | 108 | 108 | 24 | 24 | unchanged |
| instances | 1181 | 1181 | 1181 | 1181 | unchanged |
| nodes | 2361 | 2361 | 2361 | 2361 | unchanged |
| voxel_representation_indices | 8888 | 8888 | 8888 | 8888 | unchanged, and now equal |
| representations | 1236 | 1236 | 1236 | 1236 | unchanged |
| material_ranges | 2472 | 2472 | 1266 | 2472 | replica moved to real |
| decode_infos | 1236 | 1236 | 1236 | 1236 | unchanged |
| mesh_positions | 1362151 | 1362151 | 56 | 56 | unchanged |
| mesh_indices | 5749113 | 5749113 | 252 | 252 | unchanged |
| mesh_attributes | 10897208 | 10897208 | 896 | 896 | unchanged |
| bricks | 299451 | 299451 | 1252 | 2481 | replica moved |
| voxel_attributes | 18986220 | 18986220 | 63820 | 590000 | replica moved |
| payload_size | 75679092 | 75679092 | 541260 | 1106492 | replica moved |
| voxels | 1582185 | 1582185 | 3191 | 29500 | replica moved |
| sum_num_bricks | 299451 | 299451 | 1252 | 2481 | replica moved |
| sum_m_verts | 1362151 | 1362151 | 56 | 56 | unchanged |
| sum_m_tris | 1916371 | 1916371 | 84 | 84 | unchanged |
| file bytes (header line) | 56686507 | 56686507 | 541428 | 1106660 | replica moved |

The other three tiers, replica side, old -> new (old column read from
`git show 4082ce3:docs/review/w5_dev4_shape_gap.txt`, new from this branch):

| slot | B old -> new | C old -> new | D old -> new |
|---|---|---|---|
| material_ranges | 872 -> 1684 | 648 -> 1274 | 176 -> 330 |
| bricks / sum_num_bricks | 858 -> 1693 | 642 -> 1276 | 170 -> 332 |
| voxel_attributes | 48060 -> 401400 | 31180 -> 303500 | 12300 -> 80620 |
| payload_size | 369156 -> 748940 | 276612 -> 569124 | 73448 -> 146856 |
| voxels | 2403 -> 20070 | 1559 -> 15175 | 615 -> 4031 |
| file bytes (header line) | 369324 -> 749108 | 276780 -> 569292 | 73616 -> 147024 |

Everything else in those three blocks -- `material_names` 108/24, `instances`, `nodes`,
`voxel_representation_indices`, `representations`, `decode_infos`, `mesh_positions`, `mesh_indices`,
`mesh_attributes`, `sum_m_verts`, `sum_m_tris` -- is identical old to new on the replica side, and the
real halves are unchanged in every column of all four tiers. Every figure in the two tables above is
quoted from `git show 4082ce3:docs/review/w5_dev4_shape_gap.txt` against the file on this branch, so
the comparison is reproducible from the repository alone and needs no scratch directory.

Why these and only these: the round-6 law makes every representation row carry two ranges instead of
collapsing to one, and a range carries a material count, so the row count is unchanged while
`material_ranges` doubles; the same plan change widened the voxel side (each row now addresses its
fine and coarse element blocks), which is what `voxels`, `voxel_attributes`, `bricks`, `payload_size`
and the file size follow. `nodes`, `instances`, `representations`, `decode_infos`, `voxel_representation_indices`
and the whole mesh trio are properties of the ladder plan, which did not change -- the fact that they
still match the real file is the point of the probe.

### 2.3 `w5_dev4_replica_stability.txt`

| line | old | new | verdict |
|---|---|---|---|
| uncompressed A/B/C/D `run1=run2` | c56a3a827a05b958 / 9a2938433674b6d2 / 2e533fc55e182266 / 99cca4260a8f268c | f5d816786ba7cb41 / 8e181386d9beaa26 / 100813a8ff906cad / f4a574620b5c3bcd | digests moved, `deterministic=True manifest_equal=True` unchanged |
| lz4 A/B/C/D `run1=run2` | 5fed7780a54482fa / 78481e7ac46d5c6c / 202c6fc086f1df47 / afa676e254eb6253 | feb95f82887d0a2b / 2377c2acbcaa10a3 / 5eeb03027e8b6ff5 / c3b6c44f9a7f7545 | same |
| `real_sha` A/B/C/D | 20311c3d8aa70546 / 71ad639df4ecf719 / 06fea5620e634684 / 80568f377664f445 | identical | unchanged -- the shipped assets are byte-for-byte the same files |
| `replica_bytes` A/B/C/D | 178328 / 125425 / 91512 / 27962 | 626255 / 425587 / 321280 / 85524 | moved with the fixture law |
| `real_bytes` A/B/C/D | 56686507 / 54330066 / 10462304 / 6567570 | identical | unchanged |
| `bytes_match` | False x4 | False x4 | unchanged, and still the honest answer: a replica is a shape replica, not a byte replica |
| `scratch kept under ...` | `C:/Users/.../worktrees/dev4/cache/selftest/dev4_w6_stability` | `cache/selftest/dev4_w6_stability` | the offender, now relative |

The digests had to move: they hash the bytes the fixture writes, and those bytes changed when the
range law landed on `main` at `4082ce3`. They are stable across two runs on this branch, which is the
property the probe exists to check.

## 3. Goal 3 -- what the node side actually holds, and the correction to round 6

The brief for this round repeated two sentences the round-6 brief had already carried: "a shipped bake
stores exactly two voxel representation indices per node" and "a fixture replica mostly one". Neither
is what the bytes say, and the second describes a fixture state that the merged round-6 change removed.
Rather than assert either, I measured. `docs/review/w8_ladder_shape.py` (new, tracked) is a stdlib
parse of the node table -- 76 byte record, `child0` at 52, `voxel_index_count` at 72, the invalid
child index `0xFFFFFFFF` -- run identically over a shipped file and over a replica. Its tracked output:

| tier | leaf `voxel_index_count` histogram | branch histogram | leaves / branches / nodes | indices | nodes storing 2 |
|---|---|---|---|---|---|
| A real | `{5: 251, 6: 509, 7: 63, 8: 264, 9: 94}` | `{1: 1180}` | 1181 / 1180 / 2361 | 8888 | 0 |
| A replica | same | same | same | 8888 | 0 |
| B real | `{5: 200, 6: 413, 7: 1, 8: 172, 9: 1}` | `{1: 786}` | 787 / 786 / 1573 | 5656 | 0 |
| B replica | same | same | same | 5656 | 0 |
| C real | `{5: 286, 6: 332}` | `{1: 617}` | 618 / 617 / 1235 | 4039 | 0 |
| C replica | same | same | same | 4039 | 0 |
| D real | `{5: 101, 6: 45}` | `{1: 145}` | 146 / 145 / 291 | 920 | 0 |
| D replica | same | same | same | 920 | 0 |

So the real law is: **a leaf stores its archetype's whole ladder, a branch node stores one proxy row,
and the value 2 is not a shipped span length anywhere.** `voxel_index_count` per node is 5 to 9 on a
leaf and 1 on an internal node; the two figures sum to `voxel_representation_indices` (8888 = 5x251 +
6x509 + 7x63 + 8x264 + 9x94 + 1180), which the probe also checks. The number 2 that the round-6 brief
saw is real but belongs to the other table: `num_material_ranges` per representation row is 2 on all
1236 / 842 / 637 / 165 rows, which is section 2.1 above. Both readings are true, they are different
fields, and the fixture now carries both.

**Correction to `docs/review/w6_fixture_shape.md` section 4.** That note (lines 82-84) states "a leaf
stores **one** index (1180 nodes in tier A, 786 in B, 617 in C, 145 in D) and an internal node stores
its [ladder]". The split is the other way round, and the counts belong to the other kind: with
`child0 == 0xFFFFFFFF` marking the leaf (docs/FORMAT.md:316), tier A has 1181 leaves storing ladders of
5 to 9 rows and 1180 internal nodes storing one row each. A leaf is where the LOD chain lives because it
names an instance (`instance_index`, offset 60), while an internal node reaches one row per level down
the branch. The aggregate numbers in that section are correct; the sentence assigning them to node kinds
is not. I did not edit `w6_fixture_shape.md` -- it is round-6 evidence and outside this round's scope,
and rewriting evidence is worse than superseding it. This section is the correction. Two other claims in
the same paragraph stand and are re-measured here: `voxel_index_count` is the ladder length, and no tier
has a 2 in it (`twos=0` on all eight rows above).

### What was added to make it a gate

`tests/fixtures/synth_assets.py` (commit `7ad958f`):

* `SHIPPED_BRANCH_LEVELS = 1`, `SHIPPED_LADDER_MIN = 2`, and `ladder_span_expectation(plan, is_leaf,
  archetype, claims_shared)` -- one place where the writer states how many indices a node of each kind
  has to store, including the extra row a node gains when it claims a shared row;
* `bake_case["node_shape_law"]`: both histograms, the per-kind node counts, `span_total` against
  `index_array`, `empty_spans`, `wrong_leaf_spans`, `wrong_branch_spans`, `short_ladders`, `twos`, the
  plan's `branch_levels` next to `shipped_branch_levels`, and a `matches_shipped` verdict;
* the same numbers re-derived inside `_check_bake_manifest` from the node rows about to be written,
  with six refusals: spans not summing to the array, a `voxel_index_count` disagreeing with the words
  its own span names, an empty span, a leaf span that is not its archetype's ladder, a branch span
  that is not `internal_levels`, and a leaf ladder shorter than two rows.

`tests/test_fixture_shape.py` (commit `51cf278`), class `FixtureNodeShapeTest` plus
`ShippedShapeParityTest.test_the_shipped_node_shape_and_its_replica_agree_by_kind`:

* the record exists, and its two histograms are re-measured from the file through
  `synth_atree.asset_tables` rather than read off the plan -- a writer that believes it wrote a ladder
  and did not is caught;
* a leaf stores a ladder >= 2 and a branch stores `SHIPPED_BRANCH_LEVELS`;
* the spans sum to the index array, from the record and again from the bytes;
* a `shared_levels=1` asset moves both histograms (the claiming leaf gains a row, the branch node
  becomes `{2: 1}`), which is only observable if the record follows the bytes;
* two refusal tests patch `ladder_span_expectation` -- once to the round-6 misreading (every node
  stores 2), once to a leaf storing a single row -- and require `write_bake_asset` to raise;
* the parity test holds the four shipped histograms above by name and asserts `twos == 0` on both
  sides, so a ladder length drifting in the fixture fails instead of being noticed in a review note.

Red, then green. With `tests/test_fixture_shape.py` from this branch and `tests/fixtures/synth_assets.py`
restored to `4082ce3`:

```
$ py -X utf8 tests/test_fixture_shape.py
Ran 24 tests in 0.571s
FAILED (failures=8)
```

The eight are all in `FixtureNodeShapeTest`, and each fails on a named assertion rather than a
crash -- `setUpClass` reads `case.get("node_shape_law")`, so the missing record surfaces as
`AssertionError: 'node_shape_law' not found in {...}`, the missing constants as
`AssertionError: None != 1 : synth_assets does not name SHIPPED_BRANCH_LEVELS = 1 ...`, and the
missing gate as `AssertionError: RuntimeError not raised`. The 16 range-law and parity assertions
stay green in that state, which is what makes the red specific to goal 3. Restoring this branch's
fixture:

```
$ py -X utf8 tests/test_fixture_shape.py
Ran 24 tests in 0.361s
OK
```

`tests/fixtures/synth_assets.py` SELF CHECK still reports `SELF CHECK PASSED (88 assets, 0 problems)`,
and `write_bake_asset`'s measured tier lines are unchanged (8888 / 5656 / 4039 / 920 indices).

## 4. Acceptance runs

Commands, run in the worktree with no environment variable set unless the line says otherwise:

```
$ py -X utf8 tests/selftest.py --quiet --budget 120 --suite static
  suite test_static_checks            4025 ms   18 pass  0 fail  0 error  0 skip
  suite test_static_rules             1094 ms   58 pass  0 fail  0 error  0 skip
  ...
  TOTAL 81 pass, 0 fail, 0 error, 0 skip (0 blocked) in 5.31s of the 120s budget
  shipped asset evidence: tiers A,B,C,D read from <main checkout>/assets/yoshino_cherry_01
$ py -X utf8 tools/_ladder_scan.py --gate
  10.79 check: 5476 nodes, 5476 ladders, 0 findings                  exit 0
$ py -X utf8 tools/_rename.py --gate
  gate: outward copy: 1343 strings in 35 files, 60555 characters, fingerprint 2a5bbe44ca8133ce
  gate: outward copy matches the frozen point (2a5bbe44ca8133ce), 1343 strings
  gate: 2967 hits tolerated by 23 explained rows, 0 double claims     exit 0
$ py -X utf8 tools/check_ascii.py .        ASCII check ok: 147 file(s) clean
$ py -X utf8 tools/check_py310.py          Python 3.10 check ok: 105 file(s) clean
$ py -X utf8 tests/fixtures/synth_assets.py cache/selftest/dev4_w8_sc
  SELF CHECK PASSED (88 assets, 0 problems)
  bake A/B/C/D measured voxel_representation_indices 8888 / 5656 / 4039 / 920  (unchanged)
$ ATREEVIEWER_FULL=1 py -X utf8 tests/test_fixture_shape.py    Ran 24 tests in 7.919s  OK
$ ATREEVIEWER_SKIP_ASSETS=1 py -X utf8 tests/test_fixture_shape.py  Ran 24 tests in 0.070s  OK (skipped=5)
$ git log --oneline 4082ce3..dev/4-w8
  51cf278 test(shape): make the ladder distribution a gate instead of a review note
  7ad958f test(fixtures): publish and gate the node shape a shipped bake carries
  9a378e7 docs(review): re-measure the three dev4 probes on the merged fixture law
  330cfc5 docs(review): make the round-5 dev4 probes run from a tracked checkout
```

The `selftest` line that names the assets directory is the harness's own report of where it read the
shipped files, not a path this round wrote; it is printed by `tests/selftest.py` and is not tracked in
any file. The outward copy fingerprint is unchanged at `2a5bbe44ca8133ce`; nothing in this round writes
outward text and `outward_freeze.json` was not touched (`git status` shows no change under `tools/` or
`atreeviewer/`).

## 5. Limits of what was done here

* The probes are review tooling. They are not collected by `tests/selftest.py`; nothing runs them on
  CI. Their tracked `.txt` files are the contract with a reader, and those files now carry the inputs
  they were run against.
* `node_shape_law` gates `write_bake_asset` only. `write_shape_asset` deliberately builds
  `internal_levels` of 0, 2 and 3 to separate layout laws, so its assets legitimately report
  `matches_shipped=False`; the field is a measurement there, not a pass condition, and the test states
  the value it expects instead of assuming 1.
* The shipped histograms are pinned as numbers. If the shipped corpus is ever re-baked,
  `test_the_shipped_node_shape_and_its_replica_agree_by_kind` fails by design and the constants here
  have to be re-measured; that is a deliberate coupling, not an oversight.
* Not verified: that a leaf's span is ordered fine to coarse at the *node* level in the shipped files
  beyond what `test_fixture_range_law` already covers, and whether the ladder lengths correlate with
  the tier or with the tree shape. Neither is needed by the gate added this round.
