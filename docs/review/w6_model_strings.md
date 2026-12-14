# Round 7 / S6-A1 - what `core/model.py` says to a reader, reconciled against the shipped outward-copy freeze

Verifier: dev1, the full-stack lane. Baseline: `e11385d` ("docs(review): recover the round-5 audits
that only lived in gitignored cache"), branch `dev/1-w7` in the `worktrees/dev1` checkout of this
repository, started 2026-12-14.

Constraints honoured: no product file was changed (`git diff --stat e11385d` before this document is
empty), `tools/outward_freeze.json` and `tools/_rename.py` were read and never written (dev2 owns
them this round), `tests/**`, `atreeviewer/**` and the rest of `docs/**` were read only, nothing was
pushed, and this branch carries one new tracked file -- this document. Working probes stayed in
`cache/` (git-ignored).

Every number below was produced by the command printed near it, in this tree, at this commit. The
line anchors were re-extracted at `e11385d`, not inherited from `2e39fa7`: `git diff --stat
2e39fa7 e11385d -- atreeviewer/core/model.py` is empty, so `model.py` is byte-identical between the
two baselines and every `model.py` anchor here is the anchor the last round measured. The anchors in
*other* files were re-measured, and one of them had drifted (section 6, finding 5).

One correction to carry forward: the last round's report said `grep -n rank atreeviewer/core/model.py`
returns 21 lines. It returns **17** (measured again below, section 7). The 15 identifier occurrences
and the `--policy` verdicts it quoted were right; the line count was mine and it was wrong.

---

## 1. The outward set of `atreeviewer/core/model.py`, paste-able

31 distinct texts leave this module: 2 label templates, 1 debug repr template, 26 refusal texts at 28
`raise` sites, and the 2 sentences `ladder_row_error()` builds and `_voxel_end_by_error()` re-raises
as `TypeError`. Plus 4 vocabulary words and the `REP_KIND_NAMES` mapping. Each was rendered with
type-correct stand-ins before it was listed here: 0 arity mismatches, 0 newlines, 0 non-ASCII bytes,
longest emitted refusal 266 characters.

```python
# ---- user-visible content: the only two strings a reader can pick, read or screenshot ----
LABEL_TEMPLATES = (
    "node %d voxel LOD %d (%.4f)",   # model.py:1312  voxel_label(node, lod_index, lod_error)
    "node %d mesh (%d tris)",        # model.py:1317  mesh_label(node, num_tris)
)
LABEL_PATTERNS = (
    r"^node \d+ voxel LOD \d+ \(\d+\.\d{4}\)$",   # not a fixed-width float: see section 4
    r"^node \d+ mesh \(\d+ tris\)$",
)
LABEL_BYTE_BOUND_ON_SHIPPED_BAKES = 30            # measured max over 22235 labels; unbounded in general

# ---- vocabulary: exact words that reach the CLI envelope, pick and the outliner ----
VOCAB_WORDS = ("local", "assembly", "mesh", "voxel")   # model.py:26,27,28,29
REP_KIND_NAMES = {0: None, 1: "voxel", 2: "mesh"}      # model.py:38

# ---- debug surface: reachable through repr() only; nothing under cli/ or ui/ prints it ----
REPR_TEMPLATES = ("HierarchyProjection(rows=%d, max_depth=%d, leaves=%d)",)   # model.py:1288

# ---- refusals: 26 distinct texts at 28 raise sites (:522==:683, :629==:646 are reused) ----
REFUSAL_TEMPLATES = (
    "instance transform must be 3x4, got %r",                                            # :317
    "node %d references instance %d, past the instance count %d",                        # :462
    "node %d references mesh representation %d, past the representation count %d",       # :487
    "node %d voxel range [%d, %d) is outside the voxel representation index array (%d entries)",  # :522, :683
    "node %d references voxel representation %d, past the representation count %d",      # :541
    "representation %d is claimed by both a leaf and an internal node, so its space is ambiguous",  # :609
    "representation index %d out of range 0..%d",                                       # :629, :646
    "representation %d is not referenced by any node, so its space is unknown",          # :654
    "node index %d out of range 0..%d",                                                 # :670
    "hierarchy projection needs a 1-D node array, got %d dimensions",                    # :812
    "node %d names child1 %d while child0 is absent, but the node table spells a leaf as child0 == 0xFFFFFFFF",  # :824
    "row %d voxel range [%d, %d) is outside the voxel representation index array (%d entries)",   # :885
    "voxel representation index array holds a negative entry",                           # :891, no args
    "node %d names child %d, outside the node array of %d nodes",                        # :961
    "node %d names itself as its own child, so the hierarchy has no root",               # :968
    "node %d is named as a child by %d nodes (%d and %d), so the hierarchy is not a tree",  # :977
    "the node table has no root: every node is named as a child by another node, so the hierarchy contains a cycle",  # :990, no args
    "%d node(s) are not reachable from any root, the first being node %d, so the hierarchy is a cycle or a forest with a broken edge",  # :1014
    "node %d got no DFS row, which means a child link skips a level",                    # :1063
    "two nodes both project to DFS row %d, so the child links are not a tree",           # :1069
    "voxel representation index array names representation %d, past the representation table of %d rows",  # :1114
    "row %d names mesh representation %d, past the representation table of %d rows",     # :1123
    "subtree rollup expects %d rows, got %d",                                            # :1210
    "subtree rollup needs a numeric column, got %s",                                     # :1215
    "row %d has more ancestors than there are rows, so parent_row is cyclic",            # :1267
    "row %d out of range 0..%d",                                                         # :1281
)
# ---- refusals built at runtime, re-raised as TypeError at :103 ----
LADDER_REFUSALS = (
    "entry %d of the ladder is None",                                                    # :63
    "entry %d of the representation ladder is %s, which states no %s; finest_voxel/coarsest_voxel read a"
    " RepresentationId by attribute, so the caller that holds mappings or raw table rows has to normalize them"
    " first (atreeviewer/cli/controller.py does it in _ladder_rows)",                    # :67-:72, 266 chars
)
```

`model.py` contains no f-string, no `.format()` call, and no `return` of a bare string literal
(verified by AST walk in the last round and again here). So this list is closed: nothing else in
this module can reach a reader.

## 2. What each text guarantees

| text | producer | guarantee a reader may rely on |
| --- | --- | --- |
| `node %d voxel LOD %d (%.4f)` | `voxel_label` `:1312`, called only from `HierarchyIndex.representations` | arg 1 is the DFS-preorder node index; arg 2 is the position in the container's stored span, i.e. the LOD index -- not an error rank and not the `representation_index`; arg 3 is that level's `lod_error` at `%.4f` |
| `node %d mesh (%d tris)` | `mesh_label` `:1317` | the mesh row is always last in the ladder and carries no LOD number; the count is the table's own `num_tris` |
| `local` / `assembly` | `space_name` `:651`, `:653` | the only two space words; an unreferenced representation is refused (`:654`) instead of getting a third word |
| `mesh` / `voxel` | `:28`, `:29`, `rep_kind_name` `:1272`, and inside both label templates | the kind word inside a label is the same object the envelope and `pick` return, so the two channels cannot drift |
| the 26 refusal texts | the raise sites in section 1 | every one is `AtreeFormatError` on corrupt or absent data, single line, ASCII, and names both the offending index and the bound that rejected it |
| the 2 ladder refusals | `ladder_row_error` `:63`, `:67` -> `TypeError` at `:103` | fired only when a ladder entry is not attribute-shaped (`dict`, `numpy.void`, scalar); names the position and the caller that must normalize |
| `HierarchyProjection(rows=..., max_depth=..., leaves=...)` | `__repr__` `:1288` | debug only; a secondary freeze target |

## 3. Coverage against `tools/outward_freeze.json`

Baseline under test: fingerprint `2a5bbe44ca8133ce`, 1343 strings in 35 files, 60555 characters,
`generated_by: py tools/_rename.py --freeze --write`, rule as printed by the tool itself: "non-
docstring string literal under atreeviewer/ whose text contains whitespace and at least 6
characters". `atreeviewer/core/model.py` carries 46 of those entries. Entry numbers below are the
0-based positions in `copy["atreeviewer/core/model.py"]`, which is how the tool addresses entries
(`tools/_rename.py:freeze_entries` documents addressing by path plus position, never by line).

Direction 2 first, because it is short: **every frozen entry for this file comes from a real source
site.** Re-implementing the documented rule with `tokenize` and the AST docstring ranges reproduces
the file's list exactly -- 46 tokens, `multiset equal: True`, nothing extra, nothing missing, no
entry that the current source cannot produce. There is no phantom string in this file's pin.

Direction 1, the table. "verbatim" means one frozen entry equals the whole emitted text; "fragments"
means the source builds the text from several adjacent literals and only the pieces are pinned.

| site | producer | kind | emitted text | freeze pin |
| --- | --- | --- | --- | --- |
| 63 | `ladder_row_error` | refusal | `entry %d of the ladder is None` | entry 0 verbatim |
| 67 | `ladder_row_error` | refusal | the 266-char normalize-here sentence | **fragments only**: entries 1,2,3,4 (join rebuilds it exactly) |
| 103 | `_voxel_end_by_error` | re-raise | (no text of its own) | n/a |
| 317 | `instance_matrix` | refusal | `instance transform must be 3x4, got %r` | entry 5 verbatim |
| 462 | `HierarchyIndex._instance_column` | refusal | `node %d references instance %d, past the instance count %d` | entry 6 verbatim |
| 487 | `HierarchyIndex._mesh_pairs` | refusal | `node %d references mesh representation %d, past the representation count %d` | entry 7 verbatim |
| 522 | `HierarchyIndex._voxel_span_pairs` | refusal | `node %d voxel range [%d, %d) is outside the voxel representation index array (%d entries)` | **fragments only**: entries 8,9 |
| 541 | `HierarchyIndex._voxel_span_pairs` | refusal | `node %d references voxel representation %d, past the representation count %d` | entry 10 verbatim |
| 609 | `HierarchyIndex._fill_voxel_space` | refusal | `representation %d is claimed by both a leaf and an internal node, so its space is ambiguous` | **fragments only**: entries 11,12 |
| 629 | `HierarchyIndex.representation_nodes` | refusal | `representation index %d out of range 0..%d` | entry 13 verbatim |
| 646 | `HierarchyIndex.space_name` | refusal | `representation index %d out of range 0..%d` | entry 14 verbatim (same text, second site) |
| 654 | `HierarchyIndex.space_name` | refusal | `representation %d is not referenced by any node, so its space is unknown` | entry 15 verbatim |
| 670 | `HierarchyIndex.node_voxel_representations` | refusal | `node index %d out of range 0..%d` | entry 16 verbatim |
| 683 | `HierarchyIndex.node_voxel_representations` | refusal | same text as `:522` | **fragments only**: entries 17,18 -- and these differ from 8,9 (see below) |
| 812 | `HierarchyProjection.__init__` | refusal | `hierarchy projection needs a 1-D node array, got %d dimensions` | entry 19 verbatim |
| 824 | `HierarchyProjection.__init__` | refusal | `node %d names child1 %d while child0 is absent, ... child0 == 0xFFFFFFFF` | **fragments only**: entries 20,21 |
| 885 | `HierarchyProjection._voxel_flat` | refusal | `row %d voxel range [%d, %d) is outside the voxel representation index array (%d entries)` | **fragments only**: entries 22,23 |
| 891 | `HierarchyProjection._voxel_flat` | refusal | `voxel representation index array holds a negative entry` | entry 24 verbatim |
| 961 | `HierarchyProjection._derive_parent` | refusal | `node %d names child %d, outside the node array of %d nodes` | entry 25 verbatim |
| 968 | `HierarchyProjection._derive_parent` | refusal | `node %d names itself as its own child, so the hierarchy has no root` | entry 26 verbatim |
| 977 | `HierarchyProjection._derive_parent` | refusal | `node %d is named as a child by %d nodes (%d and %d), so the hierarchy is not a tree` | **fragments only**: entries 27,28 |
| 990 | `HierarchyProjection._derive_depth` | refusal | `the node table has no root: ... so the hierarchy contains a cycle` | **fragments only**: entries 29,30 |
| 1014 | `HierarchyProjection._derive_depth` | refusal | `%d node(s) are not reachable from any root, ... broken edge` | **fragments only**: entries 31,32 |
| 1063 | `HierarchyProjection._derive_rows` | refusal | `node %d got no DFS row, which means a child link skips a level` | entry 33 verbatim |
| 1069 | `HierarchyProjection._derive_rows` | refusal | `two nodes both project to DFS row %d, so the child links are not a tree` | **fragments only**: entries 34,35 -- entry 35 is `' a tree'` (7 chars) |
| 1114 | `HierarchyProjection._build_counts` | refusal | `voxel representation index array names representation %d, past the representation table of %d rows` | **fragments only**: entries 36,37 |
| 1123 | `HierarchyProjection._build_counts` | refusal | `row %d names mesh representation %d, past the representation table of %d rows` | entry 38 verbatim |
| 1210 | `HierarchyProjection.subtree_rollup` | refusal | `subtree rollup expects %d rows, got %d` | entry 39 verbatim |
| 1215 | `HierarchyProjection.subtree_rollup` | refusal | `subtree rollup needs a numeric column, got %s` | entry 40 verbatim |
| 1267 | `HierarchyProjection.ancestors` | refusal | `row %d has more ancestors than there are rows, so parent_row is cyclic` | entry 41 verbatim |
| 1281 | `HierarchyProjection._check_row` | refusal | `row %d out of range 0..%d` | entry 42 verbatim |
| 1288 | `HierarchyProjection.__repr__` | repr | `HierarchyProjection(rows=%d, max_depth=%d, leaves=%d)` | entry 43 verbatim |
| 1312 | `voxel_label` | label | `node %d voxel LOD %d (%.4f)` | entry 44 verbatim |
| 1317 | `mesh_label` | label | `node %d mesh (%d tris)` | entry 45 verbatim |
| 26 | `SPACE_LOCAL` | vocab | `local` | **not pinned** (5 chars, no whitespace) |
| 27 | `SPACE_ASSEMBLY` | vocab | `assembly` | **not pinned** (8 chars, no whitespace) |
| 28 | `KIND_MESH` | vocab | `mesh` | **not pinned** (4 chars, no whitespace) |
| 29 | `KIND_VOXEL` | vocab | `voxel` | **not pinned** (5 chars, no whitespace) |
| 38 | `REP_KIND_NAMES` | vocab map | `{0: None, 1: "voxel", 2: "mesh"}` | **not pinned** -- the values are the constants above, so there is no literal for the rule to find |

Arithmetic, checked against the file: 22 entries pin a whole emitted text verbatim (21 distinct
texts, because `:629` and `:646` are separately typed literals of one sentence) + 24 entries pin the
pieces of 11 implicit-concatenation groups that carry 10 distinct sentences = 46 entries. So:

* **No sentence is absent from the freeze**, and no frozen entry is unaccounted for. Zero gaps in
  either direction at the entry level.
* **10 of the 31 sentences (32 percent) have no whole-sentence entry.** `:522` and `:683` are the
  sharpest case: they emit byte-identical sentences, yet the freeze holds two different fragment
  pairs for them (`'...voxel representation '` + `'index array (%d entries)'` against `'...voxel
  representation index '` + `'array (%d entries)'`), because the wrapping in the source differs.
  Nothing in the baseline records that the two sites say the same thing, and nothing records that
  either fragment pair joins to a sentence a reader can receive.
* **The 4 vocabulary words and the `REP_KIND_NAMES` mapping are not pinned at all.** This is the
  documented exclusion ("a literal with no whitespace in it ... is the contract surface, and it is
  already pinned by other machinery"), so it is not a bug. The claim was checked by counting literal
  occurrences in `tests/*.py`: `"voxel"` appears in 88 test lines and `"mesh"` in 60 (for example
  `tests/test_cli_end_to_end.py:1377`, `tests/test_core_format.py:946`), so the two kind words are
  genuinely pinned outside the freeze. `"local"` appears in 10 test lines and `"assembly"` in 8, and
  whole suites alias the constant instead of the word (`tests/test_channels_synthetic.py:109-110`,
  `tests/test_cli_end_to_end.py:260-261`), so for the two space words the pin is thinner -- the
  literal is asserted mainly by `tests/test_format_synthetic.py:50-51` and
  `tests/test_render_voxel.py:2056-2082`. Six product files retype these
  two words as their own literals: `model.py:26,27`, `atreeviewer/cli/controller.py:100,101`,
  `atreeviewer/cli/_fallback.py:1221`, `atreeviewer/render/geometry.py:91,92`,
  `atreeviewer/ui/facade.py:2515`, `atreeviewer/ui/viewport_tab.py:2251`. None of those six is
  covered by an entry, so changing one word in one of them is invisible to the copy gate.
* The freeze stores the literal as written, escapes undecoded (`tools/_rename.py:freeze_body`). For
  this file that is harmless -- no entry contains a backslash -- but a consumer that compares the
  pinned text against an emitted message must decode escapes first.

Recommended shape for the gate, if dev2 wants the sentence level too (his file, his call, and the
last point is a data change so it moves the fingerprint):

1. keep the per-literal list as the change detector (it is strictly stronger than a per-sentence
   list: re-wrapping, which cannot change what a reader sees, still shows up, and `--freeze` says
   that is intended),
2. and add one derived field per file -- the joined text of each contiguous literal run, plus the
   entry positions that built it -- so a reviewer can read the sentences out of the JSON alone, and
   the 10 fragment-only sentences in this file become assertable.
3. and decide explicitly whether the four vocabulary words belong in a small declared side-list
   instead of "other machinery", because for `local`/`assembly` the other machinery is a test suite
   that aliases the constant rather than asserting the word.

## 4. What the LOD number actually looks like on the shipped bakes

`ATREEVIEWER_ASSETS=<repo>/assets/yoshino_cherry_01`, all 5460 nodes and 22235 labels, no filtering
(the probe is `cache/rd6_probe_strings.py`, landed by the leader as
`docs/review/w5_dev1_strings_probe.py`; re-run at this baseline):

| tier | nodes | voxel rows | mesh rows | LOD numbers printed | rows per LOD number | longest label | regex misses | duplicate labels |
| --- | --- | --- | --- | --- | --- | --- | --- | --- |
| A | 2361 | 8888 | 1181 | 0..8 | 0:2361 1:1181 2:1181 3:1181 4:1181 5:930 6:421 7:358 8:94 | 30 B | 0 | 0 |
| B | 1573 | 5656 | 787 | 0..8 | 0:1573 1:787 2:787 3:787 4:787 5:587 6:174 7:173 8:1 | 30 B | 0 | 0 |
| C | 1235 | 4039 | 618 | 0..5 | 0:1235 1:618 2:618 3:618 4:618 5:332 | 30 B | 0 | 0 |
| D | 291 | 920 | 146 | 0..5 | 0:291 1:146 2:146 3:146 4:146 5:45 | 29 B | 0 | 0 |

The number is a dense 0-based run starting at 0, never above 8 on shipped data, and **not width
limited**: `voxel_label(3, 10, 0.5)` is `node 3 voxel LOD 10 (0.5000)`. The error field is not width
limited either: `voxel_label(3, 0, 1e7)` is `node 3 voxel LOD 0 (10000000.0000)`. Both are why the
pattern in section 1 must be `\d+` and `\d+\.\d{4}`.

"LOD 0 = finest" is **not carried by the text**. The label asserts only "this is the n-th stored
level" (`lod_index` is `enumerate()` over the stored span); what makes n=0 the finest is the pair of
span refusals in the readers (`atreeviewer/core/container.py:766` and
`atreeviewer/cli/_fallback.py:1108`, both verified present at this baseline, message
`node %d voxel span is not stored fine to coarse: lod_error %g then %g at representation %d,
payload byte %d`). Measured on the bake: ladders whose LOD 0 row is not the least error 0, decreasing
ladders 0, voxel rows with error exactly 0.0 equal 0, labels rounding to `(0.0000)` equal 0.

Ties make the number load-bearing: on 95 ladders (A 94, B 1, C 0, D 0; fine end 0 everywhere) two
rows print identical error text, and only the LOD number separates them. A gate may therefore not use
the error field as the label key.

## 5. Where the same sentence is produced, re-measured at `e11385d`

| producer | line at `2e39fa7` | line at `e11385d` | literal form |
| --- | --- | --- | --- |
| `atreeviewer/core/model.py:voxel_label` | 1312 | **1312** (unchanged) | `node %d voxel LOD %d (%.4f)` |
| `atreeviewer/cli/_fallback.py` | 1387 | **1387** (unchanged) | `node %d voxel LOD %d (%.4f)` |
| `atreeviewer/ui/facade.py` | 2536 | **2545** (drifted +9) | `node {0} voxel LOD {1} ({2:.4f})` |

The drift is dev3's A42 merge (`atreeviewer/ui/facade.py` changed by 61 lines between the two
baselines), and the freeze is immune to it by design: entries are addressed by path plus position,
not by line. The remaining asymmetry is real: three producers, two different literal spellings of
one emitted sentence, and the freeze pins each spelling in its own file (`model.py` entry 44,
`_fallback.py` and `facade.py` entries carry the `{0}` variant). So the copy gate proves none of the
three changed; it cannot prove they still agree. `atreeviewer/core/container.py:1108` also mentions
"one mesh or one voxel LOD level" in a comment, which is outside the rule (comments excluded) and
correctly absent from the pin.

The sentence that must stay voxel-scoped is already shipped in the CLI help:
`atreeviewer/cli/protocol.py:61` reads "representations of one node, in stored order: voxel levels
from LOD0 (finest), then the mesh appended after them", and it *is* pinned by the freeze as one
whole-sentence entry in that file.

## 6. Last round's report-only findings, re-checked and dispositioned

None of these were changed by me; `model.py` is byte-identical at this baseline.

1. **`_check_row` `:1281` prints `max(0, row_count - 1)`, so an empty projection reads `0..0`.**
   Still present. Executed this round against the method as it ships
   (`py -X utf8 -c "...HierarchyProjection._check_row(stub, n)..."`, stub carrying only
   `row_count`):
   ```
   row_count=0 -> AtreeFormatError: row 3 out of range 0..0     <- names row 0, which does not exist
   row_count=1 -> AtreeFormatError: row 4 out of range 0..0     <- correct
   row_count=5 -> AtreeFormatError: row 8 out of range 0..4     <- correct
   ```
   Disposition: **accepted-as-documentation for the freeze** (the sentence is pinned verbatim as
   entry 42, so any wording fix is a copy change needing your approval plus a regenerated
   baseline), and it needs a **fix owned by dev1** in a round where wording changes are allowed --
   the guard should read `0..%d` of `row_count - 1` without the `max`, or say "the projection has no
   rows" when `row_count` is 0. Cost: one line plus a test the owner of `tests/**` adds. Not done
   here because the freeze is in force.
2. **`_voxel_flat` `:891` "voxel representation index array holds a negative entry" is unreachable
   from a shipped asset.** Confirmed on all four tiers at this baseline:
   ```
   A dtype=uint32 min=0 max=1235 count=8888 signed=False  -> astype(int64) negatives = 0
   B dtype=uint32 min=0 max=841  count=5656 signed=False  -> 0
   C dtype=uint32 min=0 max=636  count=4039 signed=False  -> 0
   D dtype=uint32 min=0 max=164  count=920  signed=False  -> 0
   ```
   and `atreeviewer/cli/_fallback.py:957` reads the same column as `<u4`. The message is only
   reachable through a hand-built signed array. `grep -rn "negative entry" tests tools docs` finds
   **no** exercise of it anywhere. Disposition: **handing over to dev6 as assigned**, with this
   evidence; entry 24 keeps the wording frozen, so dev6's work should add coverage (or delete the
   branch, which is also a copy change) rather than reword it.
3. **"LOD 0 = finest" holds inside the voxel ladder only** (the mesh row's `lod_error` is exactly
   0.0 and is last, so it would always look like the finest). Checked whether the shipped gates
   respect that: **they do.** `tools/_ladder_scan.py` claim 2 ("the label number is the stored
   position, so LOD 0 is the finest level") iterates the *voxel* rows only, and claim 3 separately
   asserts the mesh is last and appears at most once -- `mesh placement breaks` is its own counter.
   The outward help text is scoped the same way: the frozen sentence in
   `atreeviewer/cli/protocol.py` reads "representations of one node, in stored order: voxel levels
   from LOD0 (finest), then the mesh appended after them". Disposition:
   **accepted-as-documentation, no fix needed**, and section 4 of this document is the statement to
   cite if a future gate wants to compare errors across the whole ladder.
4. **The tie citation in `model.py:88-97` is accurate** (94/1/0/0 coarse end, 0 fine end), re-
   measured in section 4. Disposition: accepted-as-documentation. The UI's independent copy of the
   ruling agrees with it in wording and in number: `atreeviewer/ui/facade.py:979` states "the smaller
   LOD slot wins both ends", which is the same rule as `model.py:85-87` ("the *first* member of a tie
   group is kept ... where the first member is the smallest LOD number"), so no second ruling is
   hiding in the UI.
5. **Three producers of the identical sentence, and the line numbers drifted** for one of them:
   `facade.py` moved 2536 -> 2545. Disposition: reported to you; dev6's lockstep pin should key on
   the emitted pattern rather than the three literals, because only two of the three literals are
   even equal as text (section 5).
6. **The stale 416 in the UI is FIXED on the merged tree.** Last round I reported
   `atreeviewer/ui/facade.py:965` as still claiming "416 of tier A's 1181 multi level nodes". At
   `e11385d` dev3's `pick_voxel` docstring (`atreeviewer/ui/facade.py:979-984`) states the measured
   values -- 94 of tier A's 1181, and 95 of the 2732 multi level spans of the four shipped files
   (A 94, B 1, C 0, D 0) -- cites `tools/_order_scan.py` (which exists) and `docs/order_impact.md`
   section 0, and keeps 416 explicitly as history: "the 416 this sentence carried is what that same
   table printed before the re-bake". Cross-checked against my independent measurement in section 4:
   identical. Disposition: **closed, no action**. One stale note remains, and it is dev2's own file:
   the A42 row of `py tools/_rename.py --policy` still ends with "expires next merge: dev3 facade.py
   rank, dev5 test_core_format.py rank" although the same run reports `violation 0`.

## 7. rank census close-out for `model.py`

`grep -n rank atreeviewer/core/model.py` -> **17 lines, 19 token occurrences** (15 identifier `rank`,
plus `ranking` at `:135`, `rank` at `:1039`, `rank` at `:1043`, `ranks` at `:1081`). All 19 are
Class B (DFS preorder rank) or ordinary English; **Class A = 0, Class C = 0** -- `model.py` has no
value-ordering helper, since `_voxel_end_by_error` selects with `<` and `>` and never names a rank.

| line | form | class | disposition |
| --- | --- | --- | --- |
| 135 | prose "ranking representation indices" (`finest_voxel` docstring, the tie rule) | B prose | keep |
| 535, 536 | identifier in `_voxel_span_pairs` array arithmetic | B | keep (protected) |
| 840, 843, 846, 852 | identifier in `HierarchyProjection.__init__` | B | keep |
| 1039, 1043 | prose "DFS preorder rank" in `_derive_rows` docstring | B prose | keep |
| 1045, 1049, 1056 x2, 1060 x2, 1061, 1067, 1073 | identifier in `_derive_rows` | B | keep |
| 1081 | prose "the ranks of the child nodes" (comment) | B prose | keep |

`py tools/_rename.py --policy --only atreeviewer/core/model.py` at `e11385d`:

```
sites (0 judged as the rule's own violation class)
counts: violation 0, exempt 15, ambiguous 0, unjudged prose 0, total 15
```

with the 15 exempt tokens on 535, 536, 840, 843, 846, 852, 1045, 1049, 1056, 1056, 1060, 1060, 1061,
1067, 1073 -- every DFS line the brief protected is present and judged exempt (basis B array
arithmetic, C line anchors, or D window anchor for `:1073` inside `_derive_rows`).

Repo-wide, verified rather than trusted: `counts: violation 0, exempt 15, ambiguous 0, unjudged prose
9, total 24`. The 15 exempt are exactly mine; the 9 prose are all in `tools/_rename.py` itself
(lines 52, 54, 336, 345, 349, 377, 1404, 2239, 3459), judged `none` as "the tool that states the
rule". dev3's four `facade.py` sites and dev5's two `test_core_format.py` sites are gone, which
matches the leader's claim. Note for anyone reconciling: the scanner reports 24 occurrences while a
plain grep of `.py` files finds 85 lines containing the word, because `model.py`'s 4 prose mentions
and the other files' prose are not counted as judgements -- `--policy` output and a grep count are
not the same quantity.

## 8. Gate evidence at `e11385d`, run in this tree

```
$ py -X utf8 tools/_rename.py --policy
counts: violation 0, exempt 15, ambiguous 0, unjudged prose 9, total 24
$ py -X utf8 tools/_rename.py --policy --only atreeviewer/core/model.py
counts: violation 0, exempt 15, ambiguous 0, unjudged prose 0, total 15
$ py -X utf8 tools/_rename.py --freeze
outward copy: 1343 strings in 35 files, 60555 characters, fingerprint 2a5bbe44ca8133ce
  verdict: outward copy matches the frozen point (2a5bbe44ca8133ce), 1343 strings      exit 0
$ py -X utf8 tools/_rename.py --gate
gate: policy names judged by scope -- violation 0 / exempt 15 / ambiguous 0 / none 9 of 24 occurrences
gate: 4 allowlist rows tolerate nothing: W-POLICY-A42, W-NAMING-PRODUCT, W-HISTORY-CORE, W-HISTORY-UI
gate: cross-references resolve -- every role target names a live identifier and every file:line anchor sits inside its file
gate: outward copy: 1343 strings in 35 files, 60555 characters, fingerprint 2a5bbe44ca8133ce
gate: outward copy matches the frozen point (2a5bbe44ca8133ce), 1343 strings          exit 1  see 8.1
$ py -X utf8 tools/check_ascii.py .
ASCII check ok: 134 file(s) clean
$ py -X utf8 docs/review/check_anchors.py docs/review/w6_model_strings.md
docs/review/w6_model_strings.md    anchors: symbol    3, bare   28, locators   25, history    0,
                                   scratch   2, generic   0, defects    0 (dated log)             exit 0
$ py -X utf8 tools/_ladder_scan.py --gate
10.79 check: 5494 nodes, 5494 ladders, 0 findings
  both readers return the stored span, label from stored position, mesh last
$ py -X utf8 tools/check_py310.py
Python 3.10 check ok: 100 file(s) clean
```

### 8.1 `--gate` is red at this baseline, and the copy axis is not why

The brief asked for "`--gate` exit 0". Measured at `e11385d` it is **exit 1**. The return is
`tools/_rename.py:4074`:

```python
if remaining or unexplained or stale or broken or orphaned or origins or frozen_code:
    return 1
```

and of those seven conditions exactly one is non-empty here. Reading the printed block line by
line: `gate: no actionable hits remain` (`remaining` empty), `residue 0 ... unexplained 0`
(`unexplained` empty), no `allowlist is malformed` line (`broken` empty), the cross-reference line
prints its success form (`orphaned` empty), no `upstream claim is not substantiated` line
(`origins` empty), and the freeze prints `outward copy matches the frozen point`
(`frozen_code == 0`). What is left is `stale`, the four allowlist rows that now tolerate nothing:

```
gate: 4 allowlist rows tolerate nothing: W-POLICY-A42, W-NAMING-PRODUCT, W-HISTORY-CORE, W-HISTORY-UI
      delete them: py tools/_rename.py --drop W-POLICY-A42,W-NAMING-PRODUCT,W-HISTORY-CORE,W-HISTORY-UI --apply
```

Those rows are written into dev2's own tool, not into a data file: `tools/_rename.py:1729-1746`
(`W-POLICY-A42`, scoped to nothing, justified by "--policy reports a violation" in
`atreeviewer/ui/facade.py` and `tests/test_core_format.py`) and `:2020-2065` (`W-NAMING-PRODUCT` on
the refusal-table comments at `protocol.py:165-173` and `facade.py:638-653`, `W-HISTORY-CORE` on
`protocol.py`, `W-HISTORY-UI` on the provenance paragraph above `REPRESENTATION_KEYS` in
`facade.py`). A42's premise is verifiably spent: section 7 measures repo-wide `violation 0`, and at
`2e39fa7` the same run reported 6 violations at exactly those two files, so dev3 and dev5 landed the
renames this row was holding open. The three dev3 rows are now empty too, and their words are still
in those files (`part_index` once in each, `voxel_cluster` 7 times in `protocol.py`), which means the
scanner no longer counts those occurrences as claims the row owns -- why is dev2's call, not mine.

Two consequences worth stating plainly. First, the round-6 handover recorded "`--gate` exit 0"; that
was a claim about the verdict line, and measured against the exit status at `e11385d` the gate is
red, so section 8 stands corrected. Second, the only remedy the tool offers is on dev2's file and is
a write -- `py tools/_rename.py --drop W-POLICY-A42,W-NAMING-PRODUCT,W-HISTORY-CORE,W-HISTORY-UI
--apply` -- so I am reporting the red, not clearing it. The axis this round is actually about,
outward copy, is green: `--freeze` alone exits 0 at the unchanged fingerprint `2a5bbe44ca8133ce`.

Two readings of that ladder-scan number, because it is easy to misquote: 5494 is what the scan walks
in *this worktree*, whose `cache/` still holds the tie and synthetic fixtures the last two rounds
wrote; the four shipped files hold 5460 nodes (2361 + 1573 + 1235 + 291), which is the denominator
section 4 uses. `0 findings` is the claim, not 5494.

`check_anchors` counts 28 bare numeric cites because the coverage table's first column is a line
number by design -- this document is the pin table for one file, so the locator is the content. The
scratch cites are paths under `cache/`, which is git-ignored and therefore not resolvable:
`cache/rd6_probe_strings.py` in section 4 and `cache/rd7_base_quick2.json` in section 11 (section 8
also names `cache/rd7_base_quick.json`). The probe itself is tracked as
`docs/review/w5_dev1_strings_probe.py`. The default run reports `live defects 0` and files the
unresolvable paths under the dated-log bucket; `--strict` re-labels the same lines as defects, which
is expected for a document that cites its own scratch evidence.

## 9. Uncovered by this reconciliation

* The freeze is not wired into the test suite: `grep -rn "freeze" tests/*.py` finds only the word in
  comments, and `tests/test_gates_wired.py` calls `selfcheck`, `scan_python`, `explain`,
  `lexical_counts`, `scan_repository` and `reference_report` -- never `freeze_status`. So outward
  copy drift is caught by `py tools/_rename.py --gate` only when someone runs it by hand -- and,
  since 8.1 shows that gate exits 1 today for allowlist reasons that have nothing to do with copy,
  the signal a reviewer can actually use is `py tools/_rename.py --freeze`, which is exit 0. Owner
  dev2 (or whoever wires the gate into `--full`).
* The per-file coverage above was computed for `model.py`, which is my file. The same
  implicit-concatenation behaviour surely exists in the other 34 files (the repo-wide short-fragment
  list includes entries like `'debug '`, `', expected: '`, `'%d bytes'`), but auditing those files'
  sentence authority is not mine this round.
* Nothing was measured about whether the frozen text is what the *renderer* or the pixel baseline
  shows -- that is dev7's lane.
* The three recommendations in section 3 are data or tool changes on dev2's file, so they are
  proposals, not work I did.
* The `--quick` tier at `e11385d` is red for a reason that has nothing to do with this file or this
  branch; section 10 pins the evidence and names the owner, and section 11 records the timing.

## 10. Pre-existing red at the baseline: `test_no_machine_absolute_paths`

The quick tier reports `17 pass 1 fail` in `test_static_checks`, and the failing case is not about
copy -- it is the machine-path rule. Reproduced in isolation at this tree's HEAD (`e00bd00`, whose
only tracked change over `e11385d` is this document):

```
$ py -X utf8 -m unittest tests.test_static_checks.StaticCheckTest.test_no_machine_absolute_paths
AssertionError: ['docs/review/w5_dev4_range_law.py:24 C:/Users/',
                 'docs/review/w5_dev4_replica_stability.txt:13 C:/Users/',
                 'docs/review/w5_dev4_shape_gap.py:25 C:/Users/'] is not false :
delivered code must not hardcode a machine path
```

The third field of each offender is the marker the rule searches for, spelled at
`tests/test_static_checks.py:49-50` as `("C:" + _USER, "D:" + _USER, "HOME" + "=" + "/")` with
`_USER = "/Use" + "rs/"` so the test source does not match its own pattern. It appears above only
inside captured tool output; nothing in this document's prose writes a machine path.

Three attributions, all measured rather than assumed:

1. **Not mine.** `tests/test_static_checks.py:400-411` scans `iter_files((".py", ".wgsl", ".toml",
   ".txt"))`, so `.md` is out of the walked set; and `git diff --name-status e11385d..HEAD` is
   `M docs/review/w6_model_strings.md` only. The case was already red before my first commit.
2. **Introduced by `e11385d` itself.** `git log --oneline -1 -- <path>` returns `e11385d
   docs(review): recover the round-5 audits that only lived in gitignored cache` for all three
   files -- the same commit that recovered dev4's lost `cache/` artifacts, i.e. the fix for round
   5's delivery failure created this failure by re-landing two probes that hardcode the bake path
   (`ASSETS = pathlib.Path("<this checkout>/assets/yoshino_cherry_01")` at
   `w5_dev4_range_law.py:24` and `w5_dev4_shape_gap.py:25`) plus one `.txt` line naming a scratch
   directory (`w5_dev4_replica_stability.txt:13`). The rule itself is older than the baseline --
   `def test_no_machine_absolute_paths` sits at `tests/test_static_checks.py:400` in both `2e39fa7`
   and `e11385d`, 18 test methods in each, and the suite reported `18 pass 0 fail` at `2e39fa7`.
   Nothing tightened; the tree grew three files that violate it.
3. **Owner: dev4 as author, leader to dispatch** -- the files live under `docs/**`, which is dev8's
   lane by this round's boundary list, and I may not edit them. One-line fix per file is to derive
   the path from the environment instead of spelling it, the pattern this round's own round-5
   recovery commit used for my probes:

```
docs/review/w5_dev1_strings_probe.py:29
    ASSETS = Path(os.environ.get("ATREEVIEWER_ASSETS", str(ROOT.parent / "assets" / "yoshino_cherry_01")))
```

The copy gates do not read those lines -- `tools/check_ascii.py .` passes with the three files
present and `--freeze` is exit 0 -- so the only thing they turn red is the delivered tier. That red
is permanent until someone edits those three files: expect exactly one `FAIL` in every quick run,
and read `ok False` from this cause as known state rather than as drift. It is a different failure
from the `--gate` red of 8.1; the two have no shared cause.

## 11. Quick-tier timing at `e11385d`, and why the first JSON of this round is unusable

Two runs, both without `--budget`, both on this tree:

```
run 1  exit 3   counts {'PASS': 4, 'SKIP': 0, 'FAIL': 0, 'ERROR': 0}  ok False
                total_ms 51311.3   budget_s 50.0   suites []   witness start/end 1.40x / 1.43x
run 2  exit 1   counts {'PASS': 1152, 'SKIP': 17, 'FAIL': 1, 'ERROR': 0}  ok False
                total_ms 48420.9   budget_s 50.0   suites 16  witness start/end 1.54x / 1.10x
```

Run 1 is a collection stall, not a test result: 4 cases recorded and an empty `suites` array while
the wall clock passed the 50 s guard, so `ok False` there means "the harness ran out of budget
before the tier finished". Run 2, minutes later on the same commit, finished inside the guard at
48.42 s with all 16 suites and the single section-10 failure. Quote run 2; the 51.3 s figure from
run 1 must not be cited as a regression.

The tier's shape also changed between `2e39fa7` and `e11385d`, which is worth knowing before
comparing my two rounds' numbers:

| quantity | `2e39fa7` (last round, section 7 of the round-6 handover) | `e11385d` run 2 |
| --- | --- | --- |
| wall | 39.85 s | 48.42 s |
| pass / fail / skip | 1145 / 0 / 13 | 1152 / 1 / 17 |
| `test_cli_end_to_end` | 10328 ms | 12005 ms |
| `test_static_checks` | 2768 ms, 18 pass / 0 fail | 3803 ms, 17 pass / 1 fail |
| load witness start / end | 1.18x / 1.23x | 1.54x / 1.10x |

The tier grew as well as slowed: `1145 cases measured` at `2e39fa7` against `1153` now, i.e. `+8`
cases of which 7 pass and 1 is the section-10 failure, and `+4` skips -- all of it other members'
work landed in the merge tree, not this branch. The wall-time delta is mostly the end-to-end and UI
suites, and the run started at 1.54x against a quiet band of 1.60x -- busy, but inside. 48.42 s of a
50 s guard is a 1.6 s margin, so a re-run is not evidence of anything either way until the machine
is idle; the gate claims this document rests on (`--gate`, `check_ascii`, `check_py310`,
`--ladder_scan --gate`, `check_anchors`) were all run separately and are recorded in section 8.
