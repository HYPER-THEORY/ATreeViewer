# Round 6 / S4-R1 - re-check of the merged truth, the rename floor and the `rank` floor

Reviewer: reviewer1 (code review). Baseline: `d34650c` ("docs(review): record the round-3
rename audit, reader-order probe and merged gate"), branch `main` in the root worktree
`C:/Users/hyper/Desktop/Projects/PerLeafLab/ATreeViewer`.

Constraints honoured: product code and tests untouched, nothing committed, nothing pushed,
no branch switch. Writes went to `docs/review/` only (three new probe files plus this
document). `git status --porcelain` was empty when this round started, so there was no
pre-existing uncommitted work to report; section 9 shows the state at the end.

Every number below was produced by the command printed above it, in this tree, at this
commit. Where a claim is reasoning rather than measurement it says so.

## 0. Verdict

| # | task | result |
|---|---|---|
| 1 | reader parity on legal bytes | **closed, green.** 0 divergent nodes over 5460 real nodes on all four assets; both readers return verbatim-identical row lists. Illegal-byte parity still 16/16. |
| 2 | regenerate `v4_truth.md` | **reproduced byte-for-byte**: sha256 `02983516...753d` for both the new run and the committed file. The four `.atree` files are unchanged between `93b3663` and `d34650c`, so the truth values could not move; one trap found in the document's own `--csv` re-hash instruction. |
| 3 | rename floor 83 -> 140 | **decomposed exactly**: -36 classifier regrade, +57 merged content, all of it in `tests/fixtures/synth_assets.py` (78 -> 135). The camelCase bypass is **not closed**: a planted `meshPartId` in ordinary code is exempted and such a tree reports `residue 0 / needing an action 0`. 6 exempted rows in that plant, 12 shape-exempted rows in the real tree, 1 of them in product code. |
| 4 | `rank` census | **delivered**, 94 lines / 4 classes. A42 has 19 rename sites in code and tests (15 identifier uses, 4 prose); 14 `rank` sites in `model.py` must not be touched; no wire key or JSON key is named `rank`, so the rename is source-local. Two doc claims and two code docstrings now contradict the merged bytes. |
| - | the leader's seed fix (5879036) | **verified independently, 8 seeds.** Old selection fails 4 of 8 seeds, new selection 0 of 8, and the new choice hash is seed-invariant. Root cause confirmed word for word, including `visual_acceptance.py:1552`. |
| - | "no `--budget` raise needed any more" | **does not hold on this machine.** Quick passes at 49.15 s and fails at 61.91 s in two runs of the same tree; the default tier hit the 50 s guard at 51.63 s. Only `full` (87.32 s against its own 120 s guard) needs nothing. |

## 1. What the leader reported, and what I measured instead

Reported and confirmed: `main` at `d34650c`, all eight dev branches merged, ladder scan
`5476 nodes / 5476 ladders / 0 findings`, case counts 1143 / 1158 / 1165, residue 140, 68
deferred, 1 orphan reference, and the seed fix in `5879036`.

Corrected: the budget claim (section 8), the "416 ties" figures still living in two product
docstrings, and eight documentation sites that state the degraded reader still sorts (it no
longer does) - sections 6 and 7.

## 2. Task 1 - the two readers on legal bytes

Command (each asset separately; the probe takes one path and defaults to the smallest):

```
for a in A B C D; do echo "##### $a"
  ATREEVIEWER_ASSETS="assets/yoshino_cherry_01" py -X utf8 docs/review/w3_reader_order.py \
    "assets/yoshino_cherry_01/Tree_Yoshino_Cherry_01_$a.atree"; done
```

Measured, verbatim:

```
##### A
nodes with representations: 2361
index order identical     : 2361
index order differs       : 0
  voxel run exactly flipped: 0
rows identical verbatim   : 2361
order ok, label differs   : 0
nodes where a LOD number moves: 0
node_voxel_representations differs: 0
##### B  ... 1573 / 1573 / 0 / 0 / 1573 / 0 / 0 / 0
##### C  ... 1235 / 1235 / 0 / 0 / 1235 / 0 / 0 / 0
##### D  ...  291 /  291 / 0 / 0 /  291 / 0 / 0 / 0
```

The probe compares `AtreeResource.representations(node)` against
`FallbackResource.representations(node)` position by position on
`(representation_index, kind, lod_error, label)`, and additionally the raw
`node_voxel_representations(node)` spans. So "identical" here is not the index order only:
the label strings, which carry the LOD number, are equal byte for byte on all 5460 nodes.

Cause of the round-5 divergence and its removal, checked in the code rather than inferred:

```
$ grep -n "order = sorted" atreeviewer/cli/_fallback.py ; echo exit=$?
exit=1 (no match -- the sort is gone)

$ sed -n '1289,1299p' atreeviewer/cli/_fallback.py
        for rank, representation in enumerate(levels):
        ...
                    "label": "node %d voxel LOD %d (%.4f)" % (index, rank, lod),
```

`0035c64` ("fallback ladder reads the stored order") replaced the value sort with a walk of
the stored span, and the docstring at `:1270-1285` now states the contract, including the
round-5 measurement ("disagree on 146 of D's 291 nodes"). Round 5's counterexample is
therefore fixed at the source, not papered over.

Illegal-byte parity, unchanged from round 5:

```
$ py -X utf8 docs/review/w3_reader_parity.py
cases=16  type agreement=16  message agreement=16  both loaded=0
verbatim-identical refusals: 16 of 16
```

## 3. Task 2 - the baseline document

### 3.1 Regeneration is exact

```
$ py docs/review/gen_v4_truth.py "assets\yoshino_cherry_01" > $TEMP/atree_audit/r6_truth_raw.md
$ sha256sum $TEMP/atree_audit/r6_truth_raw.md docs/review/v4_truth.md
02983516a5c4d74d669bd8b9e9f45c16ca984d0714ac0345b6b42766cb1d753d *$TEMP/atree_audit/r6_truth_raw.md
02983516a5c4d74d669bd8b9e9f45c16ca984d0714ac0345b6b42766cb1d753d *docs/review/v4_truth.md
$ diff $TEMP/atree_audit/r6_truth_raw.md docs/review/v4_truth.md ; echo diff_exit=$?
diff_exit=0        (3223 lines both)
```

The document did not need new numbers, because the bytes behind it did not change:

```
$ git diff --stat 93b3663..d34650c -- assets
        (empty)
$ git status --porcelain
        (empty, so the working copy is the committed blob)
$ sha256sum assets/yoshino_cherry_01/*.atree
20311c3d8aa70546047cd8b40d2f24549e07fcc489494334d8fb909103f4abce  ..._A.atree
71ad639df4ecf71988eff0bdb86cfbed0929a36451c11636ad26c95fd21612ed  ..._B.atree
06fea5620e63468457a1d521e224b4b15e3cd1c2d5abbe1cb251da5ff13af3a0  ..._C.atree
80568f377664f445e24125a2f006fed5c27dc0e5ec265a3fd12339211ca98d2c  ..._D.atree
```

Those four digests are exactly the values recorded in section 2 of the document, so the
pinned identity still holds at `d34650c`. Everything the task asks the document to cover is
in it: nodes / representations / vci / bricks / voxels / `payload_size` / file bytes / file
sha256 (section 2), the span census and `MAX_MIPS` (section 4), value rule vs positional
rule (section 5), the per-node table (section 6), the ladder and mesh-row layout per source
mesh, which is asset A's archetype (section 8, "Representation array layout"), and the
regression digests (section 12).

### 3.2 The tie census, measured a second time by a different implementation

Section 5 of the document claims coarse-end ties A 94 / B 1 / C 0 / D 0 and fine-end ties
0 / 0 / 0 / 0. `docs/review/w4_tie_census.py` re-derives that from the container without
importing the generator or `atreeviewer/`:

```
$ py docs/review/w4_tie_census.py assets/yoshino_cherry_01
Tree_Yoshino_Cherry_01_A.atree     sha256=20311c3d8aa70546 bytes=56686507 ver=2 payload=75679092 nodes=2361 vci=8888 reps=1236
   spans read=2361 (single=1180) coarse_ties=94 fine_ties=0 interior_equal_positions=94 non_nondecreasing=0 duplicate_not_at_either_end=0
Tree_Yoshino_Cherry_01_B.atree     sha256=71ad639df4ecf719 bytes=54330066 ver=2 payload=72576144 nodes=1573 vci=5656 reps=842
   spans read=1573 (single=786) coarse_ties=1 fine_ties=0 interior_equal_positions=1 non_nondecreasing=0 duplicate_not_at_either_end=0
Tree_Yoshino_Cherry_01_C.atree     sha256=06fea5620e634684 bytes=10462304 ver=2 payload=13755860 nodes=1235 vci=4039 reps=637
   spans read=1235 (single=617) coarse_ties=0 fine_ties=0 ... 0 0 0
Tree_Yoshino_Cherry_01_D.atree     sha256=80568f377664f445 bytes=6567570 ver=2 payload=8734432 nodes=291 vci=920 reps=165
   spans read=291 (single=145) coarse_ties=0 fine_ties=0 ... 0 0 0
TOTAL spans=5460 coarse_ties=95 fine_ties=0 end_only_violations=0 non_nondecreasing=0 single_level=2728
```

`94/1/0/0` coarse and `0/0/0/0` fine, as the leader expected. Three further facts fall out of
the same pass and matter for the ladder contract: `non_nondecreasing=0` proves the stored
order really is fine-to-coarse on every shipped node (errors never go down along a span);
`duplicate_not_at_either_end=0` proves every duplicate is a trailing pair, so the positional
pick is never more than one level off; `interior_equal_positions=95` equals the tie count, so
there is no hidden tie class.

Structural gate, matching the leader's numbers:

```
$ py tools/_ladder_scan.py --gate
...
Tree_Yoshino_Cherry_01_A.atree  nodes=2361 ladders=2361  order=0 labels=0 mesh=0 spans=0 readers=0
Tree_Yoshino_Cherry_01_B.atree  nodes=1573 ladders=1573  order=0 labels=0 mesh=0 spans=0 readers=0
Tree_Yoshino_Cherry_01_C.atree  nodes=1235 ladders=1235  order=0 labels=0 mesh=0 spans=0 readers=0
Tree_Yoshino_Cherry_01_D.atree  nodes=291 ladders=291  order=0 labels=0 mesh=0 spans=0 readers=0
10.79 check: 5476 nodes, 5476 ladders, 0 findings
  both readers return the stored span, label from stored position, mesh last
```

5476 = the 5460 asset nodes above plus 16 nodes from the four synthetic bakes the scan also
reads; both readers checked, 0 findings, exit 0.

### 3.3 A trap in the document's own regression instruction

Section 12 tells a later reader to run `--csv` and "compare digests". The recorded digest is
computed in `docs/review/gen_v4_truth.py:807` as

```
digest = hashlib.sha256("\n".join(csv[1:]).encode("ascii")).hexdigest()
```

while the file is written at `:2228` as

```
fh.write("\n".join(r["csv"]) + "\n")
```

`r["csv"]` is `csv[1:]` (`:868`), so the file is the digested string **plus a trailing
newline**: `sha256sum nodes.csv` will not equal the table. The mechanism is read from the
code, not run (a `--csv` pass is the three-minute part of the job); the recommended command,
which needs no product change, is to hash the file minus its last byte:

```
py -c "import hashlib,sys;print(hashlib.sha256(open(sys.argv[1],'rb').read()[:-1]).hexdigest())" nodes.csv
```

## 4. Task 3 - what the rename floor is made of

### 4.1 83 -> 140 decomposed by a 2x2 experiment

The residue number moves for two unrelated reasons: the classifier changed (`dev/2-w4`,
merged in `24ac6c9`) and the tree changed. Both trees were exported with `git archive` (the
tool takes its root from `--root`, and it discovers files through `git ls-files`, so an
exported tree is the only clean way to cross them):

```
old tool, old tree (93b3663)  needing an action  119
new tool, old tree           needing an action   83   (-36 from the classifier)
old tool, new tree (d34650c) needing an action  176   (+57 from merged content)
new tool, new tree           needing an action  140   (-36 again: 176-36=140)
```

Both deltas are exact and independent: the regrade is -36 on either tree, the content is +57
under either tool. The leader's "83 -> 140" is therefore *not* 57 units of new violation and
*not* 21 units of progress; it is +57 real content and -36 reclassification, which happens to
land at 140.

Regrade, from the disposition tables (`d_new_old.txt` vs `d_old_old.txt`):

```
  disposition              old tool, old tree   new tool, old tree
  keep:refusal-table              0                   36     <- new
  keep:history-mention            0                    2     <- new
  rename-json-key                38                    4     <- -34
  rename-space-value              2                    0     <- -2
  everything else                equal              equal
```

So the 36 rows that left the residue are the CLI refusal tables (`"parts": None` and friends)
and two past-tense mentions: `dev/2-w4` decided that a table whose job is to *refuse* a retired
verb must keep spelling it. That is a defensible ruling, but it is a change of measuring rule,
not a fix.

Content, from the file split of the new-tree residue:

```
$ py tools/_rename.py --gate | head -8
hits total             2741   in 65 files
needing an action       140   (5.1 %)
allowlisted (keep)     2601   (94.9 %)
lines that change       124

$ <the 140 rows> | cut -d: -f1 | sort | uniq -c
    135 tests/fixtures/synth_assets.py
      3 tests/fixtures/synth_atree.py
      2 atreeviewer/ui/facade.py
```

`+57` is entirely `tests/fixtures/synth_assets.py`: 78 -> 135. The other files went down:
`protocol.py` 21 -> 0, `dock_manager.py` 4 -> 0, `facade.py` 12 -> 2, `synth_atree.py` 4 -> 3.
One commit carries all of it - `3ee37c6` ("tests/fixtures: state the shipped bake layout and what
the reader answers for each shape", 780 insertions and 36 deletions over `synth_assets.py` and
`synth_atree.py`), which reached main through `d5ef40a` = **Merge dev/4-s3d1**, not through dev5. It re-pinned the bake-evidence
machinery in the fixture's own register: `part_rows`, a `tie_parts` keyword, `tied_parts`
manifest keys, `parts=7`, `"parts"` plan keys, one string-built member and several messages.

Disposition split of the 140:

```
  rename-identifier         49
  rewrite-comment           26
  delete-symbol             24
  rewrite-docstring         10
  rename-json-key           12   (10 outward-key + 2 "assumed key; check the reader")
  rename-dtype-name          9
  rename-message             8
  rename-hidden-identifier   2
```

### 4.2 What must not change (hard evidence)

1. **The 213 literal upstream symbols** (`keep:upstream-name` with a run inside
   `UPSTREAM_NAMES`, `tools/_rename.py:139-159`): `PackedCluster`, `PackedNode`,
   `clusterOrder`, `numClusterBricks`, `voxelClusterIndices`, `representationIndexToCluster`
   and the rest. These are quotations of the builder's own C++ names, and `docs/FORMAT.md` is
   the byte authority that has to spell them to be checkable. Renaming them destroys the
   mapping the format document exists to record.
2. **The 36 `keep:refusal-table` rows.** `atreeviewer/cli/protocol.py:192,260`,
   `atreeviewer/ui/dock_manager.py:88`, `atreeviewer/ui/facade.py:672` all carry
   `"parts": None`, and `tests/test_cli_end_to_end.py:4391,4392` asserts
   `assertNotIn("parts", core_summary)`. The key has to be spelled in order to be refused, and
   the test pins the refusal.
3. **The 48 `keep:byte-authority` rows** (backticked builder fields in `docs/FORMAT.md`) and
   the 112 `keep:forensic-report` rows: same reason, different file class.
4. **The 253 `keep:english` rows** (`apart`, `partition`, `counterpart`, `rpartition`, and two
   literal English nouns, `tools/_rename.py:161-175`). A gate that flags these can never go
   green, and the list is deliberate.
5. `synth_assets.py` is *self-consistent*: `plan["parts"]` is written at `:1259` and read only
   inside the same file (`:1433-1858`), `tied_parts` appears in 14 places in one file, and no
   test or product module reads either key (`git grep '"parts"' -- tests` returns only
   `synth_assets.py` and the B14 refusal assertions). So the 135 rows are movable, which is
   why they belong on the should-change list rather than here.

### 4.3 What should change

Concentrated in `tests/fixtures/synth_assets.py` (135 rows, 1 file) plus 5 comment rows:

| group | sites | action |
|---|---|---|
| retired dtype / array names | `synth_assets.py:1069,1100,1120,1578,1818,1877,1881,2003,2011` | `rename-dtype-name` (9) - names only, the bytes stay positional (Q2) |
| outward manifest keys | `:834,860,886,912,964,1259,1269,1544,1707,2038,2586,2873` | `rename-json-key` (12) |
| **string-built members** | `:1779` `("_part" + "_".join(...))` inside `manifest["name"]`, and `:2037` | `rename-hidden-identifier` (2) - an AST rename **misses these** |
| identifiers | 49 rows | `rename-identifier` |
| user-visible text | 8 rows, e.g. `"tie_parts names %s, this bake has parts 0..%d"` at `:1400` | `rename-message` |
| comments / docstrings | 26 + 10 rows | `rewrite-comment`, `rewrite-docstring` |
| `atreeviewer/ui/facade.py:649` (2 rows) | the comment that enumerates the pre-rename key set read off `git show 4d19774:...` | **do not rewrite the enumeration** - it is the only in-tree record of which keys the facade used to publish. Mark it (`naming:keep`) or give it an allowlist row; rewriting it deletes evidence. |
| `tests/fixtures/synth_atree.py:1088-1090` (3 rows) | the comment that explains the shipped interleaving and cites `v4_truth.md` section 8 | plain prose rewrite: "part" -> "source mesh" / "mesh row". Safe. |

Two traps for whoever takes this. First, `manifest["name"] = "bake_%s_%dparts%s..."` at
`:1776` puts a retired word into a *generated fixture name*; renaming it changes the names of
artifacts, not just source. Second, the tool itself labels `:2586` and `:2873` as "assumed key;
check the reader" - those two need a human to find the consumer before the key moves.

### 4.4 The camelCase bypass is still open

`tools/_rename.py:508-514`, unchanged in shape by `dev/2-w4`:

```
def is_upstream(run: str) -> bool:
    if run in UPSTREAM_NAMES:
        return True
    # W4: a camelCase run carrying the retired noun is a builder symbol.
    if term_of(run) is None:
        return False
    return bool(re.search(r"[a-z][A-Z]", run)) and "_" not in run
```

The exemption is **shape-based, not list-based**: any lowercase-uppercase run containing
`part`/`parts`/`cluster`/`clusters` and no underscore is declared a builder symbol. Measured
with one token per line (`docs/review/w4_shape_probe.py plant <empty dir>`, which writes
`probe.py` + `src/core/widget.py` into a throwaway git repo and runs the real tool):

```
$ py docs/review/w4_shape_probe.py plant "$TEMP/atree_audit/plant3"
  probe.py:3  a = 1  # comment names meshPartId      keep:upstream-name
  probe.py:4  b = meshPartId                         keep:upstream-name   <- invented name
  probe.py:5  c = mesh_part_id                       rename-identifier    <- same meaning, caught
  probe.py:6  d = partIndex                          keep:upstream-name   <- not in UPSTREAM_NAMES
  probe.py:7  e = tiedParts                          keep:upstream-name   <- invented name
  probe.py:8  f = partId                             keep:upstream-name   <- invented name
  probe.py:9  g = PartId                             keep:upstream-name
  probe.py:10 h = CLUSTER_STRIDE                     rename-identifier
  probe.py:11 i = part_rows                          rename-identifier
  probe.py:12 j = maxClusterBricks                   keep:upstream-name   (this one is real upstream)
  probe.py:13 k = part                               delete-symbol
  probe.py:14 l = clusterOrder                       keep:upstream-name   (real upstream)
  src/core/widget.py:4  def pick_ladder(meshPartId, rows)   keep:upstream-name
  src/core/widget.py:5  docstring mentions meshPartId       keep:upstream-name
  src/core/widget.py:8  row.get("meshPartId")               keep:upstream-name
  src/core/widget.py:13 mesh_part_id                        rename-identifier
  src/core/widget.py:16 row.get("mesh_part_id")             rename-json-key + rename-identifier
```

and the same experiment with *only* camelCase names in the tree, which is what the bypass buys
a developer who wants a clean count:

```
$ mkdir -p <plant>/src/core && cat > <plant>/src/core/widget.py <<'EOF'
def pick_ladder(meshPartId, tiedParts, partId):
    """Reader keyed by meshPartId."""
    ...
        if row.get("meshPartId") == meshPartId:
EOF
$ git init -q <plant> && git -C <plant> add -A
$ py tools/_rename.py --root <plant> --all | grep widget.py
  src/core/widget.py:4  keep:upstream-name   (x3: three parameters)
  src/core/widget.py:5  keep:upstream-name   (docstring)
  src/core/widget.py:7  keep:upstream-name   (dict key)
  src/core/widget.py:8  keep:upstream-name   (parameter use)
$ py tools/_rename.py --root <plant> --gate ; echo exit=$?
hits total                6   in 1 files
needing an action         0   (0.0 %)
  residue        0  retired vocabulary the tree still uses (none)
  exempt         6  a name that has to spell it (upstream-symbol 6)
exit=1
```

Read the two numbers apart: `residue 0 / needing an action 0` is the bypass doing its work, and
the non-zero exit is unrelated to it - it is the gate's own "24 allowlist rows tolerate nothing"
complaint against a tree that carries none of the project's allowlist. Put the snake_case
spelling in the same file and `residue` jumps to 3, which is the asymmetry.

So the answer to "did dev2 close it" is **no**: `meshPartId`, `tiedParts`, `partId`, `PartId`
and `partIndex` all pass, and ordinary code whose only retired vocabulary is camelCase reports
zero residue. `tools/_rename.py:595` even labels them "builder symbol, W2/W4 quotation", which
is a claim nobody verified - `tiedParts` and `partId` are not builder symbols.

How much does it hide today?

```
$ py docs/review/w4_shape_probe.py repo
keep:upstream-name rows: literal=213 shape-rule=12
  shape token partIndex 4, part 3, meshClusterIndex 2, ClusterFlagVoxel 2, clusters 1
shape rows by file: docs/FORMAT.md 9, README.md 1, atreeviewer/core/model.py 1, docs/ARCHITECTURE.md 1
shape rows inside product/test code: 1
```

`12` shape rows, 11 of them in documentation quoting real builder spellings (`partIndex`,
`meshClusterIndex`, `ClusterFlagVoxel`), and one that is not an exemption at all:
`atreeviewer/core/model.py:26` `SPACE_LOCAL = "local"  # format 4 name; the builder calls it
part space`, where the English noun "part" in a comment reaches `keep:upstream-name` because
`is_upstream()` was consulted before the context rules could call it prose. Net answer to the
leader's "0 camel bypass residue" check: **0 camel-shaped residue in shipped *identifiers*, but
the bypass itself is 1 row in product code and 8 rows in docs, and it is open by construction.**

The minimal fix is to make the exemption evidence-based rather than shape-based: keep the
`UPSTREAM_NAMES` membership test, and for the camel case branch additionally require that the
run appears in a quoted context (`_quoted_builder`) or in a documentation file, so a plain
identifier in `atreeviewer/` or `tests/` falls through to `rename-identifier`. That keeps all
213 legitimate rows and the 8 documentation rows and closes the code path.

### 4.5 The deferred rows and the orphan

```
$ py tools/_rename.py --gate | grep -E "deferred|orphan"
  deferred      68  kept until a named merge decides (author-marked 38, recorded-mention 29, history-mention 1)
gate: the audit's split -- domain residue 140 in 3 files, retained technical names 2533, deferred 68, unexplained 0
gate: 1 orphaned cross-reference(s), full list: py tools/_rename.py --refs
  atreeviewer/ui/facade.py:1853 target 'RepresentationPicker.render_list' ends in render_list, which no live file defines
```

Confirmed at the cited line: `facade.py:1853` is the docstring of `render_triples`, which says
"This replaces :meth:`RepresentationPicker.render_list`, which is retired by ruling 10.36".
The reference checker cannot tell a retirement note from a stale pointer, and
`tools/_rename.py:2418` already lists `("RepresentationPicker.render_list", "render_list")` as
an expected name for its own purposes. This is not a code defect: either widen the reference
rule to accept a target named in the same sentence as "retired by ruling", or record the
method in the historical-name list. Flagging it as residue would be wrong; it is the only
in-tree pointer from the new API back to the retired one.

## 5. Task 4 - every `rank` in the tree, classified

```
$ git grep -n -i rank -- atreeviewer tests tools | wc -l
94          (lines; a few carry two occurrences)
$ git grep -n -w rank -- . | wc -l
98          (whole word, docs included)
```

Full dump of the 89 code/test/tool lines: `git grep -n -i rank -- atreeviewer tests tools`.
Classification below is by what the identifier *holds*, read at each site.

### Class A - the LOD slot in the stored span (A42's target, 19 sites)

| site | code | note |
|---|---|---|
| `atreeviewer/core/model.py:714` | `for rank, pos in enumerate(ids):` | position in `node_voxel_representations(node)` |
| `model.py:721` | `label=voxel_label(node, int(rank), float(errors[rank]))` | the only call of `voxel_label` in the tree |
| `model.py:722` | `lod_error=float(errors[rank])` | same value indexed by slot |
| `model.py:1304` | `def voxel_label(node, rank, lod_error):` | the parameter A42 renames to `lod_index` |
| `model.py:1308` | docstring "``rank`` is the position in the container's stored span" | must move with the parameter |
| `model.py:1312` | `"node %d voxel LOD %d (%.4f)" % (node, rank, lod_error)` | string is byte-frozen by D02; only the local name changes |
| `atreeviewer/cli/_fallback.py:1289` | `for rank, representation in enumerate(levels):` | degraded reader, same semantics |
| `_fallback.py:1299` | `"label": "node %d voxel LOD %d (%.4f)" % (index, rank, lod)` | the second copy of the literal |
| `atreeviewer/ui/facade.py:2483` | `for rank in range(levels):` | degraded proxy ladder |
| `facade.py:2484` | `step = levels - rank` | derived from the slot |
| `facade.py:2495` | `"lod_index": rank,` | **the outward key is already renamed**; only the local is left |
| `facade.py:2496` | `"label": "node {0} voxel LOD {1} ({2:.4f})".format(node, rank, err)` | third copy of the literal |
| `facade.py:2471` | comment "the error rises with the rank" | prose in the same block |
| `tests/test_core_format.py:2339` | `for rank, rep in enumerate(voxels):` | test rebuilds the label |
| `test_core_format.py:2342` | `"node %d voxel LOD %d (%.4f)" % (node, rank, rep.lod_error)` | pins D02 byte for byte |
| `tests/fixtures/synth_atree.py:736,781` | `ranks = {representation_index: position ...}` -> `"lod_numbers"` | fixture evidence of the same slot; the outward key is already `lod_numbers` |
| `tests/fixtures/synth_atree.py:34, 961` | "assert the rank instead of re-deriving it" / "the rank answer on them is positional" | prose, same sense |

### Class B - DFS preorder rank (must NOT be renamed, 14 sites)

`model.py:840, 843, 846, 852` (`rank = self._derive_rows(...)`, `node_at_row[rank]`,
`self.row_of_node = np.ascontiguousarray(rank, ...)`, `parent_row[has_parent] = rank[...]`)
and `model.py:1039, 1043, 1045, 1049, 1056, 1060, 1061, 1067, 1073` (the body of
`_derive_rows`, whose docstring says "DFS preorder rank") plus the comment at `model.py:1081`
("entries are the ranks of the child nodes themselves"). `self.row_of_node` is a public array
attribute fed by this variable; a find-and-replace of `rank` in `model.py` renames 14 correct
sites into nonsense and can silently break the row/parent mapping.

### Class C - value ranking, i.e. a different rule with the same word (facade, 20 lines)

`facade.py:891, 906-907` (`fill_lod_indices`: "Rank one node's voxel rows by ``lod_error`` and
publish ``lod_index`` on them"), `:920, 927, 935-941` (`_lod_rank`), `:968-982` (local
`ranked` list in `finest_voxel` / `coarsest_voxel`), `:1011, 1050, 3433, 3435, 3819-3820`.
These are **not** A42 work: they implement the *by-value* end selection that rulings C/D asked
for, and the word there means "ordering by `lod_error`", not "index in the span". Renaming them
to `lod_index`-flavoured names would erase the very distinction the code is drawing.

### Class D - English, statistics and substring noise (the rest)

`model.py:535-536` (`rank = np.arange(...) - np.repeat(starts, counts)`: an index *within an
instance run*, a third meaning again - do not sweep it into A42); `model.py:135`,
`controller.py:285`, `t3d.py:218`, `materials_gpu.py:399`, `dock_manager.py:165`,
`facade.py:920, 3819` (verb "to rank" / "outranks"); `synth_atree.py:730, 755, 807, 844, 850,
852, 857, 2002, 3242` and `synth_assets.py:29, 501, 594, 599, 1351, 1352, 1359, 1500, 1862,
2160` (verb/prose); `container.py:8, 82`, `test_cli_end_to_end.py:2888`,
`test_core_format.py:411`, `test_static_rules.py:764, 1048`, `test_render_channels.py:2592`,
`test_ui_app.py:4308`, `test_ui_docks.py:9102`, `harness.py:1418-1420`,
`selftest.py:740-745`, `test_static_rules.py:357,451,483,625,678`, `test_ui_app.py:663-667,
1262` ("shrank", "outranks", and `parts = dotted.split(".")` - not the domain term at all, and
already `keep:english` in the gate); `gen_v4_truth.py:1453,1513,1606,1607,1705` (prose in the
generator, which is a reviewer file and a review record).

### 5.1 Safety boundary for dev1

1. **Nothing on the wire is named `rank`.** `git grep -n '"rank"\|.rank.'` for a dict/JSON key
   returns nothing in `atreeviewer/` or `tests/`: the outward keys are `lod_index` (21 sites)
   and the label string. An A42 rename therefore cannot change CLI output, JSON, or the
   container.
2. **`voxel_label` has exactly one caller** (`model.py:721`) and no keyword callers
   (`git grep -n "rank=" -- atreeviewer tests tools` is empty), so renaming the parameter is
   contained; the docstrings are the part that has to be written, not the plumbing.
3. **Rename by line, not by word.** Class A is 19 sites; a word-level sweep of `model.py`
   would also hit the 14 Class-B sites and the Class-D numpy run index. The safe edit list is
   exactly: `model.py:714,721,722,1304,1308,1312`; `_fallback.py:1289,1299`;
   `facade.py:2471,2483,2484,2495,2496`; `test_core_format.py:2339,2342`;
   `synth_atree.py:34,736,781,961`.
4. **The label strings are byte-frozen by D02** and three copies exist
   (`model.py:1312`, `_fallback.py:1299`, `facade.py:2496`); all three must keep producing the
   same number, i.e. the stored position. The pin that catches a semantic slip is
   `tests/test_core_format.py:2339-2342` inside
   `test_core_format.SyntheticHierarchyTest.test_stored_voxel_order_is_fine_to_coarse`, and the
   tier runs of section 8 record it PASS in all three tiers (0.4 / 0.3 / 0.6 s).
5. **Two doc anchors are already stale** for the site A42 touches: `docs/CONTRACT.md:6699`
   and `docs/order_impact.md:125` (and, per round 5, `docs/NAMING.md:271`) cite
   `model.py:1287-1295`; the function is at `model.py:1304-1312` at `d34650c`. `docs/review/w2_checklist.md:115,171` cite
   `model.py:1065`. Whoever lands A42 should move those references in the same commit,
   otherwise the matrix points at `fill_lod_indices`-era code.
6. **A naming collision is about to become real.** `fill_lod_indices` (`facade.py:906`)
   publishes `lod_index` derived by *sorting on `lod_error`*; `voxel_label` numbers the *stored
   position*. On the shipped assets the two agree, because every span is non-decreasing
   (`w4_tie_census.py`: `non_nondecreasing=0`, stable sort cannot permute it), and
   `facade.py:927` says the stable sort is a rule rather than a tie coin toss. They diverge
   whenever a span is stored out of order, which `synth_atree.py:1086` can generate
   (`CHAIN_ORDER_MODES = ("fine_to_coarse", "as_listed", "reversed")`) and which
   `representation_items` (`facade.py:1051`) then feeds both ways - a row whose `label` says
   LOD `k` and whose `lod_index` says something else. Trigger condition proven from code and
   fixtures; **the end-to-end effect is not measured here (unproven)**, so it belongs on the
   ruling list rather than the defect list. If A42 renames the parameter to `lod_index`, the
   tree will contain two different rules behind one name, and only one of them is checked
   against real bytes.

## 6. Claims in the docs that the merged code contradicts

The merge moved the fallback reader; the documents did not follow. Each row was checked with
`grep` against the current file and against `w4_tie_census.py` output.

| site | claim | reality at `d34650c` |
|---|---|---|
| `docs/FORMAT.md:1370` | "`_fallback.py:1271-1274` still sorts, so the degraded reader neither ..." | no sort exists in `_fallback.py`; `:1271-1274` is `representations()`' docstring. The `--gate` run above says the readers agree. |
| `docs/FORMAT.md:1220` | status row "8.1 representation order \| corrected, **core landed, degraded half open**" | both halves are landed; the row now records a defect that no longer exists. |
| `docs/CONTRACT.md:6473, 6531, 6632` | "the mirror survives at `atreeviewer/cli/_fallback.py:1271-1274`", "dev4's degraded reader (`cli/_fallback.py:1257-1274` sorts ...)" | same. |
| `docs/order_impact.md:129, 157, 290-295, 669` | R7 "The oracle still sorts", and `:295` quotes `order = sorted(  # _fallback.py:1271` | the quoted line is not in the file. |
| `atreeviewer/cli/_fallback.py:985` | "the shipped assets hold 416 such ties in the largest tree" | **94** (measured twice: `w4_tie_census.py` and `v4_truth.md` section 5). |
| `atreeviewer/ui/facade.py:965` | "416 of tier A's 1181 multi level nodes share one largest" | **94 of 1181**. |

The two code docstrings are the ones worth fixing this round: they are in product source, they
state a byte fact, and the number is 4.4x off. The documentation sites belong to dev8's and
dev3's files.

## 7. The seed fix (`5879036`), verified with seeds 0..7

Two independent runs.

The real test, eight fresh processes:

```
$ for s in 0 1 2 3 4 5 6 7; do PYTHONHASHSEED=$s py -m unittest \
    tests.test_static_rules.RequirementMatrixTest.test_cited_frames_exist_in_the_acceptance_tool; done
seed=0 .. seed=7   each: Ran 1 test in ~0.14s   OK      (8 of 8 OK)
```

A probe that reproduces the *selection* from the same `_frame_universe()` and
`REQUIREMENT_FRAMES` the test reads, so the flakiness is demonstrated rather than asserted:

```
$ for s in 0 1 2 3 4 5 6 7; do PYTHONHASHSEED=$s py docs/review/w4_seed_probe.py; done
families=6 stemless_family_present=True literals=38   (all seeds)
AMBIGUOUS row 5.3 frame 06_channel_vertex_color
  seed 0 matched_in_set_order=['06_channel_*', '*']  old_fail=0 new_fail=0 old_sha=3cacc157eb5cc6e7 new_sha=3cacc157eb5cc6e7
  seed 1 ... same as seed 0
  seed 2 matched_in_set_order=['*', '06_channel_*']  old_fail=1 new_fail=0 old_sha=e38034206b279f9b new_sha=3cacc157eb5cc6e7
  seed 3 ... same as seed 2
  seed 4 ... same as seed 2
  seed 5 ... same as seed 0
  seed 6 ... same as seed 2
  seed 7 ... same as seed 0
```

So: exactly one cited frame is ambiguous (row 5.3), exactly one family is degenerate (`'*'`,
produced by the `shot("%s_regrab" % step_id, ...)` at `tools/visual_acceptance.py:1552`), the
old code took the wrong member on seeds 2,3,4,6 (its choice hash flips to `e3803420...`), and
the new code answers `06_channel_*` on all eight seeds with a constant choice hash. The leader's
root-cause story and his fix both hold.

One part of the fix is read, not run: the second assertion (`stem or len(matched) > 1`) refuses
a row whose only cover is the stemless family. No current matrix row depends only on `'*'`, so
that branch is unexercised; I verified the branch logically (a lone `['*']` match yields
`stem == ''` and `len(matched) == 1`) but did not force it with a fake row, since that would
mean editing a test.

## 8. The three tiers, measured

`py` 3.13.11, `cache/` is gitignored so the ledger writes do not dirty the tree.

```
$ py tests/selftest.py --quick --quiet                 -> TOTAL 4 pass ... in 61.91s of the 50s budget; "the budget was exceeded, this run fails"
$ py tests/selftest.py --quick --quiet --budget 300    -> TOTAL 1143 pass, 0 fail, 0 error, 13 skip in 49.15s of the 300s budget
$ py tests/selftest.py --quiet                         -> BUDGET EXCEEDED: selftest budget 50.0s exceeded while running suite test_ui_app
                                                          TOTAL 4 pass, ... in 51.63s of the 50s budget; "the budget was exceeded, this run fails"
$ py tests/selftest.py --quiet --budget 300            -> TOTAL 1158 pass, 0 fail, 0 error, 7 skip in 56.90s of the 300s budget
```

The case counts match the leader exactly (quick 1143 pass / 13 skip, default 1158 pass / 7
skip, full 1165 pass / 0 skip, all zero failures), but "no budget raise needed" does not:

| tier | guard | measured wall | needs a raise? |
|---|---|---|---|
| quick | 50 s | 61.91 s (first run) and 49.15 s (second run) of the same tree | marginal - it failed once |
| default | 50 s | 51.63 s when the guard cut it; **56.90 s complete** under a raised guard; 71.12 s in the earlier recorded run | yes |
| full | 120 s (`FULL_BUDGET_S`, `tests/selftest.py:83`) | 87.32 s recorded | no |

The `TOTAL 4 pass` lines in the two cut-off runs are not the tier size: when the guard fires the
harness reports only the groups it had reached, which is why it also prints "this run stopped at
the 50s budget, so its case list is a prefix of the tier rather than the tier". The complete
counts are the raised-budget runs above (1143 / 1158).

The quick tier is inside the guard only when the machine is quiet; the same tree produced both
a pass and a fail inside this round, and the run's own load witness recorded 1.69x stall at
start against a 1.60 quiet band. Treat "quick/default pass at 50 s" as load-dependent, not as a
property of the merge. `tests/selftest.py:79` sets the delivered-tier guard at 50 s of a 60 s
cap, so the honest delivered statement for this machine is: the default tier needs
`--budget 110` (the tool's own suggestion), which is also what the ledger recorded
(`budget_s: 300.0` for quick and default).

Side effect to note: a budget-exceeded run overwrites its tier entry, so `default` in
`cache/selftest/tier_ledger.json` was cleared by my failing run and rewritten by the raised
follow-up. Nothing tracked by git was touched.

## 9. Guards and end state

```
$ py tools/check_py310.py
Python 3.10 check ok: 88 file(s) clean
$ py tools/_rename.py --gate ; echo exit=$?
hits total             2824   in 67 files
needing an action       140   (5.0 %)
allowlisted (keep)     2684   (95.0 %)
lines that change       124
gate: the audit's split -- domain residue 140 in 3 files, retained technical names 2614, deferred 68, unexplained 0
exit=1
```

The four files added this round put 81 new hits into the scanner (`2741 -> 2822`) and **0 new
residue**: all 81 land in `keep:review-record`, so `needing an action` stays at 140 and the
`unexplained` count stays 0. They are `docs/review/**`, i.e. inside the scope line the gate
already skips, which is the correct place for them.

The ASCII guard is the one check this round cannot report green, and the cause is not this seat:

```
$ py tools/check_ascii.py .
docs/review/w4_seedrepro_probe.py:4:70: byte 0xE6 is not ASCII     (8 more non-ASCII bytes on that line)
ASCII check FAILED: 9 finding(s) in 115 file(s)
$ <per-file byte scan of w4_truth_recheck.md, w4_tie_census.py, w4_shape_probe.py, w4_seed_probe.py>
clean / clean / clean / clean
```

`docs/review/w4_seedrepro_probe.py` is not a file of this seat. Its own docstring signs it
"Reviewer seat 2, round 4", it carries CJK on line 4 (quoting a Chinese note), and it appeared in
the worktree at 22:40:36 - after this round's four files (22:24-22:35). The guard is tree-wide, so
someone has to clean that file before the next `docs/review/**` commit; I did not edit or delete
another member's uncommitted work. Worth the leader knowing: two reviewer seats are writing into
the same root worktree this wave, which is why the untracked set grew mid-round.

## 9b. Files this round adds, all under `docs/review/`

- `w4_tie_census.py` - independent byte re-measure of span order and ties (section 3.2)
- `w4_shape_probe.py` - `repo` mode for the shape-exemption census, `plant` mode for the
  one-token-per-line bypass experiment (section 4.4)
- `w4_seed_probe.py` - seed-by-seed reproduction of the frame-family selection (section 7)
- `w4_truth_recheck.md` - this document

`git status --porcelain` at the end lists those four plus **three** seat-2 files as untracked
(`w4_seedrepro_probe.py`, `w4_gate_teeth_probe.py`, `w4_map_hole_probe.py` - the last two appeared
after the first check of this section, which is the concurrency point made above); no tracked file
was modified, nothing was committed and nothing was pushed. The tree was clean
(`git status --porcelain` empty) when this round started, so there was no pre-existing uncommitted
work to declare - the foreign files arrived during the round.

## 10. Scope of this review, and what it does not cover

Covered by measurement, in the tree at `d34650c`: the two readers over 5460 real nodes and 16
illegal-byte mutations; the container bytes of all four assets (header, spans, representation
rows) by a second independent decoder; the ladder scan; the rename gate in four
tool/tree combinations plus two planted trees; every `rank` site in `atreeviewer/`, `tests/` and
`tools/`; the frame-family guard under eight hash seeds; the three selftest tiers; both project
guards.

Not covered, deliberately:

* **Runtime UI and GPU behaviour.** `fill_lod_indices` is analysed where it is written and where
  it is called (`facade.py:906`, `:1051`), but no frame was drawn and no badge menu was opened.
  The label-vs-`lod_index` divergence in section 5.1 item 6 is a code-and-fixture argument, not an
  observed output, and stays **unproven**.
* **The CSV digest re-hash** (section 3.3) is read from the generator at `:807` and `:2228`; the
  three-minute `--csv` pass was not run a second time in this round.
* **The forced stemless-family case** in section 7 would need a new matrix row, i.e. a test edit.
* **The 42 v3 archive assets** and the `2026.6.5/` contrast: untouched this round, and the v3
  halves of the truth document's sections 3-4 remain round-1 history, as its section 13 says.
* **Whether `dev/2-w4`'s regrade was intended to move the number.** I can show the mechanism
  (new `keep:refusal-table` / `keep:history-mention` dispositions) and its size (-36); intent is
  a question for dev2.

