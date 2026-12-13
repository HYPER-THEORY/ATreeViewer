# W3 numbers check - independent re-verification of dev5's truth table

Reviewer: reviewer1 (1 hao code reviewer). Round 4 / S2-R1, goal 1.
Repository state at review time: `main` HEAD `33abbc1` (Merge dev/2-rename), with
`db99be8` (docs(review): regenerate the v4 truth baseline) already merged into it.
Scope discipline: this round I wrote files only under `docs/review/` and nothing else.
No commit, no push, no branch switch, no pytest. Interpreter `py` (3.13.11).

## 0. Verdict

dev5's `cache/w3_numbers/constants.json` reproduces **exactly** on every field that the
two documents share. I found **no numeric disagreement and no wrong structural
conclusion**. The only differences are (i) one measurement scope that is spelled
differently, (ii) name/key mappings that my comparison script had to be taught, and
(iii) one quantity in dev5's reconciliation block whose *name* ("ladder") does not
describe what it counts. Sections 3, 4, 6 and 7 below give the evidence for each.

Both structural claims the leader asked about are true on the current bytes:

* (a) "representation table is, per part: the mesh row and then that part's voxel
  ladder" - **true for the archetype prefix of the table**, with a tail that is *not*
  part ladders (section 4).
* (b) "A's 94 coarse ties all come from archetype 0's duplicated
  `lod_error = 0.0258899592` (rows 661/472 voxels, 140/111 bricks)" - **true exactly**,
  bit-for-bit (section 5).

## 1. Method, and why it is independent

Three scripts, all stored in this directory so anyone can re-run them:

```
py -X utf8 docs/review/w3_numbers_probe.py assets/yoshino_cherry_01 <out.json>
py -X utf8 docs/review/w3_numbers_diff.py  <out.json> cache/w3_numbers/constants.json
py -X utf8 docs/review/w3_census_axis.py   assets/yoshino_cherry_01 cache/w3_numbers/constants.json A
```

The probe reads only the bytes of the four top-level `*.atree` files (`root.glob` is one
level deep, so `assets/yoshino_cherry_01/2026.6.5/` is not touched) and imports nothing
from `atreeviewer/`, nothing from `docs/review/gen_v4_truth.py`, and nothing from
`cache/w3_numbers/w3_probe.py`. Offsets and element sizes are re-typed by hand from the
builder header as audited in round 1 (`docs/review/layout_audit.md`), so a rename in the
product cannot silently move this instrument. It derives counts from the header count
words at byte 120, decompresses the LZ4 frame that starts after the 168-byte header, and
walks nodes / representation rows / index entries with `struct.unpack_from`.

Determinism: I ran the probe twice. The two JSON files compare equal
(`identical: True`). Full cost is well under a second per run (lz4 decode of the four
files dominates); the report the leader has seen is from the same bytes as the recheck.

Guards that the probe asserts rather than assumes, all green on all four assets:
`sum(voxel_index_count) == len(voxel_representation_indices)`, every index slot claimed
exactly once (0 duplicates, 0 holes), every span in range, node rows are DFS preorder
with children after parents and 0 unreachable nodes, brick rows identity,
`decode_info_index` identity, mesh position ranges tile the position array, instance
ownership bijective on leaves.

## 2. The numbers both documents state

| asset | file | sha256[0:12] | file bytes | payload | nodes | leaves | internal | instances | reps | vci | bricks |
|-------|------|--------------|------------|---------|-------|--------|----------|-----------|------|-----|--------|
| A | Tree_Yoshino_Cherry_01_A.atree | 20311c3d8aa7 | 56686507 | 75679092 | 2361 | 1181 | 1180 | 1181 | 1236 | 8888 | 299451 |
| B | Tree_Yoshino_Cherry_01_B.atree | 71ad639df4ec | 54330066 | 72576144 | 1573 | 787 | 786 | 787 | 842 | 5656 | 253500 |
| C | Tree_Yoshino_Cherry_01_C.atree | 06fea5620e63 | 10462304 | 13755860 | 1235 | 618 | 617 | 618 | 637 | 4039 | 89597 |
| D | Tree_Yoshino_Cherry_01_D.atree | 80568f377664 | 6567570 | 8734432 | 291 | 146 | 145 | 146 | 165 | 920 | 34853 |

Every value in that table is dev5's value and my value at the same time; the four
sha256 digests match in full (`same True` in the comparison output), not just truncated.
Also agreed per asset, with identical values: `container_version` 2, `format_version` 4,
`flags` 1 (LZ4 frame magic `04 22 4d 18` present), header `payload_size` == decompressed
length == `sum(counts[i] * element_size[i])`, material-name blob 108 bytes,
`num_materials` 2, material ranges 2472/1684/1274/330, decode infos == reps
1236/842/637/165, mesh vertices 1362151/1362151/151558/151558, mesh indices
5749113/5749113/639228/639228, triangles from rows 1916371/1916371/213076/213076,
voxels from rows 1582185/1412957/511397/199227, mesh attribute stride {8}, voxel
attribute stride 12, `mip_max` 16/16/13/10, `mip_distinct` 17/17/14/11 with
`mip_by_class = {leaf: [0], internal: [1..mip_max]}`, mesh row id lists, max span
9/9/6/6, leaf span census, coarse/fine/interior tie counts, decreasing spans 0,
`first_tied_nodes`, `strictly_increasing_spans`, the reference-structure block
(`rows_owned_by_leaves_only`, `rows_owned_by_internals_only`, `rows_owned_by_both`,
`row_sharing_max_nodes_per_row`, `vci_max_reference`, `rows_unreferenced`), and the
instance-leaf bijection.

## 3. The 16 "DIFFER" lines per asset are artefacts, resolved by hand

`docs/review/w3_numbers_diff.py` compares by name, and the two documents spell several
quantities differently, so its raw output says `agree=45 differ=16 scope/only=21` per
asset. Every one of the 16 resolves to agreement under the definitions below; I checked
each pair value by value, so this is not an assumption that the rest agree.

| dev5 field | my field | relation | check |
|----------|----------|----------|-------|
| `bricks` | `bricks_from_rows`, `bricks_count` | identical (299451 / 253500 / 89597 / 34853) | equal |
| `guards.sum_counts` | `vci_entries` | identical (8888 / 5656 / 4039 / 920) | equal |
| `guards.rows_referenced` | `rows_referenced_by_leaves + rows_referenced_by_internal - rows_referenced_by_both` | equal, and equals `voxel_rows` (1229 / 835 / 634 / 162) | equal |
| `guards.rows_unreferenced` (id list) | `rows_referenced_by_nobody` (count) | same set, mine is a count: 7 / 7 / 3 / 3, and the ids are exactly the mesh rows | equal in content |
| `guards.leaf_mesh_row_ids` | `mesh_row_ids` | identical lists | equal |
| `guards.vci_max_reference` | `internal_reference_max_row` | 1235 / 841 / 636 / 164, i.e. `representations - 1` | equal |
| `guards.row_sharing_max_nodes_per_row` | largest key of `leaf_refs_per_row_hist` | 260 / 209 / 286 / 101 | equal |
| `guards.voxel_rows_num_bricks_ne_num_voxels` | `voxel_rows` | 1229 / 835 / 634 / 162 | equal |
| `guards.strictly_increasing_spans` (in `order`) | `positional_pick_is_value_pick["leaf"]` | 1087 / 786 / 618 / 146 | equal |
| `order.span_census` (all nodes) | `internal_vc_census` + `leaf_vc_census` | dev5's census has the extra key `"1"` for the 1-row internal spans; removing it leaves my leaf census exactly | equal in content |
| `header.counts`, `header.num_materials` | `counts[...]` | same integers, different container shape | equal |
| `order.multi_level_spans`, `order.repeat_error_in_span` | `max_span`-family keys | dev5 emits both, I emit the tie counters instead; values follow (A: 1181 multi-level spans, 94 repeats) | implied equal |

The one difference that is not an artefact is a scope choice, and it is harmless:

```
DIFFER stream_checks.voxel_attribute_stride_values mine=[12] dev5=[0, 12]
```

dev5 censuses `voxel_attribute_stride` over **all** representation rows, so the mesh rows
contribute the value 0; I census only rows whose flag says voxel, so I see only 12. Both
read the same four bytes per row; neither is wrong. Worth one sentence in dev5's doc so a
reader does not hunt for a stride of 0 among voxel rows.

## 4. Structural conclusion (a): true for the archetype prefix, plus a tail that is not a ladder

Reading the representation table by its flag bit (bit 0, `ClusterFlagVoxel` = 1) gives
alternating runs, and for A they start exactly as dev5 says:

```
flag runs (A): M 0..0, V 1..9, M 10..10, V 11..18, M 19..19, V 20..27, M 28..28, V 29..35, ...
mesh_row_ids (A): [0, 10, 19, 28, 36, 43, 50]      (B identical, C/D: [0, 7, 14])
```

So "mesh row, then that part's voxel ladder" holds for the first seven archetypes: A/B
ladders are 9, 8, 8, 7, 6, 6, 5 rows and C/D are 6, 6, 5. Two things must not be lost
from that sentence, and dev5's constants.json carries them as numbers even though its
prose reads as one rule:

1. **The mesh rows are not in any node's span.** `mesh_rows_referenced_by_a_node_span`
   is 0 on all four assets, and dev5's `guards.rows_unreferenced` is exactly the mesh row
   id list. A leaf reaches its mesh through
   `node.mesh_representation_index`, never through
   `voxel_representation_indices[voxel_index_offset, +count)`. A reader that walks the
   span to build the chooser will miss the mesh level; that is the reason the chooser has
   `ladder + 1` rows.
2. **After the last ladder the table is one voxel row per internal node, not more
   ladders.** A and B: 1180 and 786 rows starting at row 56; C and D: 617 and 145 rows
   starting at row 20. The arithmetic closes exactly:
   `56 = 7 mesh + (9+8+8+7+6+6+5) = 7 + 49` for A/B and
   `20 = 3 mesh + (6+6+5) = 3 + 17` for C/D, and `internal_reference_min_row` measures
   56 / 56 / 20 / 20 while `internal_vc_census` is `{1: N}`.

A flag-only scan cannot find that boundary: it merges the last part's ladder into the
internal tail. My probe shows the trap directly - `part_ladder_lengths` keyed by mesh row
gives A `{0: 9, 10: 8, 19: 8, 28: 7, 36: 6, 43: 6, 50: 1185}`, where the last entry is
5 + 1180. The bound has to come from the node table, which is what dev5's
`rows_owned_by_internals_only` and `vci_max_reference` do.

Independent corroboration from the shipped suite: `cache/tmp_selftest_quick.txt` prints,
for asset D, `real D representations by space: {'local': 20, 'assembly': 145}`. That is
exactly this structure read through the product: 20 = 3 mesh + 17 ladder voxel rows
(local space, reached through leaf nodes) and 145 = one row per internal node (assembly
space), summing to D's 165 representation rows. My bytes, dev5's JSON and the product's
own census agree on the same decomposition.

## 5. Structural conclusion (b): A's 94 ties are one duplicated row pair, confirmed bit-for-bit

The tied pair is rows 8 and 9 in A's table, which belong to the ladder that follows mesh
row 0, i.e. archetype 0:

```
tied_row_detail (A): rows [8, 9], errors [0.025889959186, 0.025889959186],
                     float32 bits ['2e17d43c', '2e17d43c'],
                     num_voxels [661, 472], num_bricks [140, 111], owned_by_parts [0]
tied_row_group_count (A): 1      distinct_tied_row_groups: {'(8, 9)': 94}
coarse_ties: 94   fine_ties: 0   interior_duplicates: 0   rule_disagreement_nodes: 94
leaf span census (A): {5: 251, 6: 509, 7: 63, 8: 264, 9: 94}
```

Every link in the claim is measured, not inferred:

* There is exactly **one** tied row pair in the whole table (`tied_row_group_count` 1),
  and its two `lod_error` fields are bit-identical (`2e17d43c`), so this is a duplicated
  value, not a rounding coincidence.
* `661`/`472` voxels and `140`/`111` bricks match the leader's numbers exactly.
* `owned_by_parts` is `[0]`: the pair sits in the ladder whose mesh row is 0, i.e.
  archetype 0.
* All 94 coarse-end ties are spans containing that pair, and the count equals the leaf
  span length 9 in the census: the 94 leaves that own archetype 0's full ladder are
  precisely the leaves whose span contains both rows 8 and 9
  (`tied_leaf_part_rows` = [0], `tied_internal_nodes` = 0).
* `rule_disagreement_nodes` is 94 = `coarse_ties`: on every tied node the positional
  rule (`span[-1]`) and the value rule (first maximum) name different rows, and on every
  untied node they agree. So the tie is the only source of positional-rule error in this
  bake.
* Duplicate `lod_error` values do exist elsewhere in the table (A has 28 duplicated voxel
  error values, e.g. rows 66/82 and 121/130 in C/D's shared mesh), but
  `interior_duplicates` = 0 means no span ever contains a duplicate pair other than the
  coarse end, so no other node is ambiguous.

For the other assets, again agreeing with dev5: B has exactly one tie, and it is the same
pair (rows 8/9, same bits, same 661/472 voxels and 140/111 bricks, archetype 0); C and D
have zero. 94 + 1 + 0 + 0 = 95 nodes in this bake are affected, which is what my
`docs/review/v4_truth.md` section 4 states; the 416/318/264/27 = 1025 figures are the
previous bake and appear in that document only as history.

## 6. A quantity in dev5's reconciliation block is mislabelled

`reviewer1_reconciliation.current_A.node_ladder_census` runs from 1 to 22 and sums to
2361 (nodes); `leaf_ladder_census` runs to 22 and sums to 1181 (leaves). Neither is the
ladder the rest of the round talks about: max node span and max part ladder are both 9
(section 4), and `mip_max` is 16. I identified the quantity rather than flagging it:

```
py -X utf8 docs/review/w3_census_axis.py assets/yoshino_cherry_01 cache/w3_numbers/constants.json A
  h1 union of ids over node+ancestors   max=22 sum=2361 MATCH=True
  h2 own span + ancestor count          max=23 (no match)
  h3 distinct errors over node+ancestors max=21 (no match)
```

`h1` reproduces dev5's census **exactly**: it is the number of distinct representation row
ids reachable from a node by walking its own span plus the spans of all its ancestors.
That is a useful quantity (it bounds the levels a path can show) and it is the only one
of the three that reaches 22, but the name "ladder" collides with the two quantities the
team already calls a ladder. Recommend dev5 renames those two columns to something like
`path_reachable_rows_census`, because `MAX_MIPS` sizing has already been argued from three
different axes in this project (9 / 16 / 22) and only one of them is the per-node span.

## 7. dev5's comparison against my published baseline is one revision stale

`reviewer1_reconciliation.guard_a_published` quotes `len(voxel_representation_indices) =
13549` and `sum_voxel_index_count = 13549`, with the note that I "counted about 10.47 rows
per leaf too many". Those are the numbers of my **round-2** document, which measured the
previous bake. Filesystem order proves the sequence, and there is no dispute about it:

```
17:23:06  cache/w3_numbers/constants.json   (dev5 read the doc as it stood then)
17:27:30  cache/w3_numbers/triage.md
17:51:14  docs/review/v4_truth.md           (regenerated from the current bytes)
18:35:44  db99be8 committed / 33abbc1 merged
```

In the committed `v4_truth.md` the string `13549` occurs once, in the sentence that lists
the old figures as history, and the live table says A `vci` 8888 with the same guard
equation I re-measured in section 2. The rest of dev5's reconciliation block already
agrees with the current bytes and with my document, and its two spot checks are good
independent work: `rows_71_72` reports `still_tied: False` and
`value_0_008521_occurrences: 0`, and `node_13` is `is_leaf: False` with span length 1 -
both consistent with what I measure. So this is not a defect in dev5's numbers; it is a
defect in the *provenance label* of that block, and it should be re-run against
`db99be8` so nobody reads an accusation that the current document does not deserve.

## 8. Not verified, and why

* I compared dev5's `default_samples`, `span_table`, `node_lod_error`, `row_lod_error` and
  `voxel_row_lod_error` only where they overlap the fields in section 2; I did not
  re-derive each sampled default pick, because `docs/review/v4_truth.md` section 9 already
  carries my own exhaustive per-node value-vs-positional pick comparison (1087 / 786 / 618
  / 146 agree, 94 / 1 / 0 / 0 differ) and the two are the same statement.
* The `.atree` files are untracked, so this table is pinned to the digests in section 2 and
  to nothing in git. If the assets are re-baked again, every number here is history.
* Header fields that the v4 layout leaves unused (`num_rays`, `ray_backup`, `separable`,
  normal/UV bit fields, voxel NDF/opacity, `has_tangents`, `has_vertex_colors`) were read
  and matched against dev5's `header` block, but they carry no behaviour in the viewer, so
  a disagreement there would not have changed my verdict.
