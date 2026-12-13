# Round-2 completeness checklist (v4 + terminology), acceptance gate form

Reviewer: 2. Baseline `4d19774` on `main`, root checkout. No product file was
modified; the only file written by this pass is this checklist. Every line below
was re-read from the tree at this baseline, and every "current behaviour" column
comes from an executed probe, not from reading code.

## 0. Gate status at baseline (run these first; they are the acceptance shape)

| probe | command | result at `4d19774` |
| --- | --- | --- |
| loader is v4 | `py -c "import atreeviewer.core.container as C; print(C.HEADER_SIZE, C.SUPPORTED_FORMAT_VERSIONS, C.ARRAY_ELEMENT_SIZES[1], tuple(C.INSTANCE_DTYPE.names))"` | `168 (4,) 52 ('transform', 'max_scale')` -- done |
| oracle reader is v4 | `py -c "import atreeviewer.cli._fallback as F; print(F.HEADER_SIZE, F.SUPPORTED_FORMAT_VERSIONS, tuple(F.INSTANCE_DTYPE.names))"` | `168 (4,) ('transform', 'max_scale')` -- done |
| fixtures are v4 | `py -c "import sys; sys.path.insert(0,'tests/fixtures'); import synth_atree as S; print(S.FORMAT_VERSION, S.ELEMENT_SIZES[1])"` | `4 52` -- done |
| **product loads a real asset** | `py -m atreeviewer.cli --command "load assets/yoshino_cherry_01/Tree_Yoshino_Cherry_01_D.atree"` | **FAILS**: `ok=false err="ValueError: no field of name part_index"` -- **BLOCKER** |
| ASCII gate | `py tools/check_ascii.py` | `87 file(s) clean` |
| py310 gate | `py tools/check_py310.py` | `74 file(s) clean` |

**B0 (blocking, one root cause).** The core reader cannot open any v4 asset.
The first raise is `atreeviewer/core/model.py:342` inside
`HierarchyIndex.__init__`, reached from `core/resource.py:128` in
`AtreeResource.load` (`resource.py:154`). Consequence measured end to end:
`load`, `info`, `nodes`, `representations`, `describe`, `node draw`, `pick` all
answer `ok=false`, and only the no-asset verbs (`stats`, `quit`) succeed. This
is the same root cause as items 1.1-1.5 below, so **all five `part_index` reads
must land in one commit (dev1 + dev3 together)**, otherwise round 2 cannot be
tested at all and every other line of this checklist stays unverifiable.

Independently confirmed by two readers that the v4 truth for the asset the suite
uses is different from what the tests pin (see 6-M9): `container.parse_header`
and `_fallback.FallbackResource` agree byte for byte.

## 1. Every `part_index` read and residual reference

### 1.1 Live reads (product code) -- 5 sites, all raise today

| file:line | current behaviour | owner | risk |
| --- | --- | --- | --- |
| `atreeviewer/core/model.py:342` | `part[good_inst] = instances["part_index"][inst[good_inst]]` inside the ownership build; **raises `ValueError: no field of name part_index`** and kills `load` | dev1 | blocker; also the only writer of `HierarchyIndex.mesh_owner_part` (`:347`) |
| `atreeviewer/core/resource.py:809` | `node_summary` sets `part` from `instances["part_index"][instance]` | dev1 | unreachable until 1.1 is fixed; NAMING B07 deletes the key |
| `atreeviewer/core/resource.py:911` | `parts()` returns `sorted(set(... instances["part_index"]))` | dev1 | NAMING B14 deletes it; callers of `.parts()` must go too |
| `atreeviewer/cli/controller.py:871` | `info`: `out["parts"] = sorted({... instances["part_index"]})` | dev3 | NAMING B14 |
| `atreeviewer/cli/controller.py:989` | node row `part` from `resource.instances["part_index"][instance]` | dev3 | NAMING B07/B20 |

Total live `instances["part_index"]` expressions: **5** (measured, not
counted from a doc). `docs/v4_gaplist.md:474` says "7 read sites"; the current
tree has 5 -- the other two were in code round 1 already deleted. Do not reuse
that number.

### 1.2 Derived names that exist only because of `part_index` -- 9 more sites

| file:line | name | owner | note |
| --- | --- | --- | --- |
| `core/model.py:275` | `"mesh_owner_part"` inside the projection slot-name tuple | dev1 | a renamed array with a stale name string reads as a missing column |
| `core/model.py:294`, `:340`, `:343`, `:347` | `owner_part` array, its fill, `self.mesh_owner_part = owner_part` | dev1 | NAMING P1 -> delete; replace with `representation_nodes` / `representation_owner_node` (NAMING 3.3) |
| `core/resource.py:376-378` | `part_of_mesh_cluster()` reads `hierarchy.mesh_owner_part` and maps a negative to `None` | dev1 | **a 6th consumer of the hole that never says `part_index`**, so a `grep part_index` pass misses it |
| `cli/controller.py:982-991` | tries `resource.part_of_mesh_cluster(mesh)`, then the direct read -- **both inside `except Exception: part = None`** | dev3 | the **silent** path: once 1.1 is fixed the `part` key survives and becomes `None` for every node; only a value assertion catches it, and `test_core_format.py:1369` is the only one |
| `core/resource.py:816` | `"part": part` in the `node_summary` dict | dev1 | key deletion (B07) must be in the same commit as `controller.py:1000` |
| `cli/controller.py:1000` | `"part": part` in the node row | dev3 | exact-key-set tests fail if only one side moves |
| `cli/_fallback.py:1021`, `:1052` (round-1 tally) | no live `parts()` today; `dir(FallbackResource)` shows none | dev6 | already done -- verified by probe |
| `ui/facade.py:2067`, `:2949`, `:3381` | stand-in `nodes[node]["part"] = node`, `first_of(row, ("mesh_cluster","part"))`, `row.get("part")` | dev7 | the stand-in invents `part == node`; deleting B07 upstream makes this the only source of the value, so it must go in the same commit as `controller.py:1000` |
| `tests/test_core_format.py:721, :723, :726, :2670` | `part_of_mesh_cluster` expectations and `int(index.mesh_owner_part[cluster]) == -1` | dev5 | 4 more stale assertions beyond the 3 direct reads in 1.3 |

### 1.3 Test-side reads -- 11 stale call sites (7 below, 4 listed in 1.2), 3 already broken

| file:line | current behaviour | owner | risk |
| --- | --- | --- | --- |
| `tests/test_core_format.py:692` | asserts `res.part_of_mesh_cluster(mesh) == int(res.instances["part_index"][instance])` | dev5 | raises today once a fixture asset is loaded |
| `tests/test_core_format.py:719` | same expression in a per-node loop | dev5 | same |
| `tests/test_core_format.py:1369` | asserts `data["part"] == instances["part_index"][data["instance"]]` | dev5 | pins the key that NAMING B07 deletes |
| `tests/test_core_format.py:241`, `:294` | `synth_atree.MeshSpec(..., part_index=0)` | dev4 | **`TypeError` today**: `MeshSpec.__init__` (`synth_atree.py:487-491`) takes only positions/triangles/material_per_tri |
| `tests/test_core_format.py:253-255` | `builder.add_instance(part, matrix)` | dev4 | **raises today** by design: `synth_atree.py:648-652` refuses an integer first arg with "the v3 part index argument is gone" |
| `tests/test_channels_synthetic.py:144` | `MeshSpec(..., part_index=0)` | dev4 | `TypeError` today |

### 1.4 Docs, comments and generated output -- 65 remaining mentions

Word-total for `part_index` across the tree: **76 occurrences in 16 files**.
Breakdown of what each copy is, so nobody re-counts it as work:

* product code comments, all *correct* historical statements: `cli/_fallback.py:29, 91, 194, 1044, 1534`; `core/container.py:9` -- 6 hits, keep (dev6 only re-words if the prose says something false).
* fixture comment `tests/fixtures/synth_atree.py:161` -- 1 hit, keep (dev4).
* `docs/FORMAT.md:192, 654, 942, 979` (4), `docs/CONTRACT.md:109, 1584` (2), `docs/NAMING.md` (12), `docs/v4_gaplist.md` (20), `docs/review/*` (18) -- dev8, informational.
* CLI-visible output: **none left**. Verified: no `info`/`describe`/`nodes` path prints `part_index`; the only user-visible remnant is the *value* `"part"` and the *key* `part` (items 1.1/1.2), not the field name.
* Diagnostic JSON: `tools/visual_acceptance.py` writes no `part_index`; it writes `parts_lost_below` (`:2570`) which is NAMING Q8 and means outline rows, not parts -- **do not rename it mechanically**.

## 2. Every place that judges fine/coarse by position

Measured ground truth first, because three documents disagree about it:

```
py - <<'PY'
import atreeviewer.cli._fallback as F
r=F.FallbackResource.load("assets/yoshino_cherry_01/Tree_Yoshino_Cherry_01_D.atree")
n=4; off=int(r.nodes["voxel_index_offset"][n]); cnt=int(r.nodes["voxel_index_count"][n])
ch=[int(c) for c in r.voxel_cluster_indices[off:off+cnt]]
print(ch, [float(r.clusters["lod_error"][c]) for c in ch])
PY
```

`[12..21]`, errors `[0.00176 ... 0.00582, 0.00852, 0.00852]` -- stored order is
**ascending error = fine to coarse**, and **the two coarsest levels tie on the
real asset** (dev7's `docs/order_impact.md:49-59` measured the same: 18-35
percent of multi-level nodes repeat the coarsest value, none repeats the finest).
That tie is what makes every tie-break below load-bearing rather than academic.

Curated count: **21 order/rank sites** in 5 product files, plus 4 frozen
assertions.

| file:line | current behaviour | owner | risk if untouched |
| --- | --- | --- | --- |
| `core/model.py:480` | `order = np.argsort(-errors, kind="stable")` -- re-imposes coarse->fine regardless of file order | dev1 | this is *the* sorter; the user ruling (order_impact.md:127) is to delete it |
| `core/model.py:467-469` | docstring: "The container stores ... already in descending lod_error order, so the first entry is the coarsest" -- **false for v4** | dev1 | the false claim is quoted by `docs/CONTRACT.md:720` ("coarse to fine is the stored order") |
| `core/model.py:910-912` | second docstring repeat of the same claim, used to justify the batch tie-breaks | dev1 | same |
| `core/model.py:922-937` | batch scan `for step in range(max_levels)`: `cluster = flat[offsets[at] + step]` (`:926`), `higher = err > coarse_err[at]` (`:928`), `lower = err <= fine_err[at]` (`:933`) -- strict/non-strict comparison encodes "first stored max" and "last stored min" | dev1 | after the sort is deleted these two comparisons are the only tie-break left; with the real tie above, flipping one silently changes which cluster the whole tree draws |
| `core/model.py:1065-1068` | `voxel_label(node, rank, lod_error)` -> `"node %d voxel LOD %d (%.4f)"`, docstring "Coarse to fine rank" | dev1 | the printed LOD number is inverted vs the file's LOD0=finest (`docs/FORMAT.md:237`) |
| `core/resource.py:344` | `return reps[0]` for an internal node ("coarsest") | dev1 | becomes "finest" the moment the sorter goes |
| `core/resource.py:348` | `return reps[-1]` for a meshless leaf ("finest") | dev1 | becomes "coarsest" |
| `cli/controller.py:1046` | `item["selected"] = index == len(reps) - 1` -- marks the list end as selected | dev3 | position test, not a kind test; flips with the order |
| `cli/controller.py:1118-1121` | comment freezing "reps[0] is the coarsest ... reps[-1] the finest" and naming `tests/test_static_rules.py` as the drift guard | dev3 | the comment is the only statement of intent for the copy below |
| `cli/controller.py:1125` | `picked = reps[0]` (branch) | dev3 | flips |
| `cli/controller.py:1129` | `picked = reps[-1]` (meshless leaf) | dev3 | flips |
| `cli/controller.py:1151-1154` | `_match_representation`: when the default row is absent, `return reps[-1]` | dev3 | fourth distinct meaning for the list end |
| `cli/controller.py:1175-1176` | `pick <n>` resolves a bare number as **list position** `reps[number]` | dev3 | user-visible: `pick 11 0` stops meaning "coarsest". NAMING B02/Q6 leaves the grammar token unchanged, so this is a silent behaviour change for scripts |
| `cli/_fallback.py:1090-1093` | `order = sorted(range(len(clusters)), key=lambda p: -lod_error)` -- the oracle re-imposes coarse->fine | dev6 | the oracle is the cross-check; if it keeps sorting while core stops, the two readers disagree on every multi-level node and the cross-check loses its meaning |
| `cli/_fallback.py:1104` | inline label `"node %d voxel LOD %d (%.4f)" % (index, rank, lod)` | dev6 | second hard-coded copy of the label format (see 3.x) |
| `ui/facade.py:789` | `return dict(dict_rows[0])` -- "no row marked default, so the first row stands in" | dev7 | order-dependent stand-in, guarded only by `boundary_shape_note` |
| `ui/facade.py:2078-2081` | stand-in comment: "LOD 0 is the coarsest proxy ... Read the other way round, every consumer that trusts section 3 -- including `default_representation` below -- takes the list end for the finest level and draws the coarsest one" | dev7 | the author already wrote the failure mode out |
| `ui/facade.py:2266` | stand-in `return dict(rows[0])` | dev7 | flips |
| `ui/facade.py:2270` | stand-in `return dict(rows[-1])` | dev7 | flips |
| `ui/facade.py:3018` / `:3022` | `entries[0] if entries else None` twice in the UI fallback chain | dev7 | order-dependent default |
| `cli/_fallback.py:940` | `value = "part" if child0 == INVALID_INDEX else "assembly"` -- derives space from leaf-ness, not position | dev6 | safe, listed so it is not "fixed" by mistake |

Frozen order assertions that must move with them -- **4**:
`tests/test_cli_end_to_end.py:1135` ("voxel levels must be listed coarse to
fine"), `:2446` ("node %d is not coarse to fine"),
`tests/test_static_rules.py:1116`+`:1126` ("representations must arrive coarse to
fine"), and the fixture writer `tests/fixtures/synth_atree.py:535-556`
`order_voxel_chain` (already v4: "fine to coarse, LOD0 first") with its call sites
`:713`, `:946`.

Non-issues to save time: `hierarchy_outline.py:769-791` and
`visual_acceptance.py:2752` say "finest" about **mip bands**, a different ladder;
`decode.py:114, 158` "ascending" is mask-bit order; `controller.py:3545`
`argsort(-counts)` is a histogram. None is a representation-ladder read.

## 3. Duplicate implementations of the default-representation rule and the labels

Exact count, since the request asked for a number: **8 functions answering
`default_representation`, of which 6 derive the answer themselves and 2 only
delegate**. Grouping them by whether they can hold an opinion is the part that
matters for ownership.

| # | file:line | role | owner |
| --- | --- | --- | --- |
| 1 | `core/resource.py:329-348` | **the authority** (docstring: "neither the UI nor the CLI may re-implement it") | dev1 |
| 2 | `core/model.py:901-951` `_build_representatives` | vectorised batch copy, three-branch mirror | dev1 |
| 3 | `cli/controller.py:1086-1129` | degraded copy, reached when the resource lacks the method (`getattr` at `:1099`) | dev3 |
| 4 | `cli/_fallback.py:1076-1104` | independent reader's ordering + label, "runs against this reader whenever the core one is absent" (`:1083`) | dev6 |
| 5 | `ui/facade.py:2251-2270` | UI stand-in resource, full three-branch copy with positional ends | dev7 |
| 6 | `ui/facade.py:3004-3022` | UI client copy; falls back to `chosen_cluster`, then `entries[0]` | dev7 |
| 7 | `ui/facade.py:758-789` | module function; falls back to "default/selected" row, then **row[0]** | dev7 |
| 8 | `ui/facade.py:1142-1160` `_swept_default` | delegate only; returns `None` rather than guessing (the safe one) | dev7 |

Extra derived copies to count separately:

| file:line | what it duplicates | owner |
| --- | --- | --- |
| `core/resource.py:805` + `:830` | calls the authority, re-emits it as the dict key `default_representation` | dev1 |
| `cli/controller.py:1033`, `:1149`, `:1452` | three call sites of its own copy | dev3 |
| `ui/facade.py:807`, `:1515`, `:2394`, `:2418` | four consumers of the UI answer | dev7 |
| `core/model.py:1065` `voxel_label` / `cli/_fallback.py:1104` inline literal | **2** copies of `"node %d voxel LOD %d (%.4f)"`; `mesh_label` has 1 (`model.py:1071`) | dev1 / dev6 |
| `cli/controller.py:1080` `"node %s %s cluster %s"` / `ui/facade.py:2998` `"node {0} {1} cluster {2}"` | **2** more label formats that no core path produces -- NAMING D04/D05 | dev3 / dev7 |
| `tests/selftest.py:262-264` | probes `"AtreeResource.node_summary"`, `"AtreeResource.cluster_summary"`, `"AtreeResource.default_representation"` by dotted string | **nobody** (see 6-M3) |

Verdict for the acceptance table: 6 derivations + 4 label formats = **10 places
where one rule is written down**. `tests/test_static_rules.py:1078-1126` is the
only mechanism that keeps copies 1 and 3 equal (node-by-node comparison, per
`controller.py:1121`), and it compares **only** those two. Copies 2, 4, 5, 6, 7
have no drift guard at all.

## 4. Fail-open `space` branches (round-1 F1), current state and blast radius

`docs/NAMING.md:158` (A09) **does** propose changing the value:
`SPACE_PART = "part"` -> `SPACE_REPRESENTATION = "representation"`, and dev2
correctly files it as unresolved **Q1**. Until Q1 is ruled, treat the value as
frozen; here is exactly who is exposed if it changes.

| file:line | test | fail-open direction today | owner | effect of an unrecognised value |
| --- | --- | --- | --- | --- |
| `cli/controller.py:1485` | `if space == "part"` | positive equality; else branch = "leave transform identity" | dev3 | a part-space representation is drawn **untransformed**; no error, `last_error` untouched |
| `core/resource.py:733` | `if geo.space == SPACE_PART` | positive equality; else = return positions as-is | dev1 | same wrong transform via `transformed_positions` / `assembly_bounds` (`:741`) |
| `render/geometry.py:885` | `view[21] = 1 if str(space) == "assembly" else 0` | inverse test; unknown -> lane 21 = 0 | dev7 | shader takes the part path; GPU-side, invisible to Python |
| `render/geometry.py:1426` `transform_for` | `if space == "assembly": return eye(4)` | inverse test; unknown -> multiply by node transform | dev7 | assembly proxies get double-transformed |
| `render/geometry.py:829` | `space: str = "part"` default argument | silent default | dev7 | every caller that omits the argument gets part |
| `render/geometry.py:1303` | `space=str(getattr(geo, "space", "part"))` | silent default on a duck-typed seam | dev7 | a renamed field reads as part |
| `cli/_fallback.py:549` | `self.space = str(kwargs.get("space", "part"))` | silent default | dev6 | oracle drifts the other way |
| `cli/_fallback.py:940` | derives `"part"`/`"assembly"` from leaf-ness | no default | dev6 | consistent |
| `ui/facade.py:2075`, `:2103`, `:2434` | stand-in writes/reads the literal | no default beyond `:2434` `.get("space","part")` | dev7 | UI shows the wrong space |
| `render/shaders/common.wgsl:67` | comment `// 0 = part, 1 = assembly` | documentation only | dev7 | comment lies; lane 21 semantics unchanged |

Who is affected after the change to `local`/`assembly` + raise (the shape Q1
forces you to pick):

* `render/geometry.py:885` and `:1426` become exhaustive only if the raise is put
  in a single normaliser. Today `transform_for` raises **only** when the resource
  refuses to answer (`:1418-1425`), never when the value is unknown -- that is the
  one-line place to add it, and it is dev7's file.
* `cli/controller.py:1485` and `core/resource.py:733` are reached on **every draw
  and every bounds query**, so a raise there turns a wrong picture into a visible
  command error. Both must raise, or the fail-open survives.
* `tests/test_render_voxel.py` has 14 `"part"` and 10 `"assembly"` literals and is
  the only suite that pins lane 21 (`test_render_voxel.py:2018`
  `int(view[21]) == 1`) -- it pins the assembly direction **only**, so today
  nothing catches a part value that stops matching.
* `tests/fixtures/synth_atree.py:614`, `:620` (`space: str = "part"` defaults),
  `:641`, `:731` (branching on the string) and `tests/fixtures/synth_assets.py:157-187,
  271-275` (explicit `space="part"` / `"assembly"`) -- dev4. A value change there
  is what makes the fixture stop contradicting the reader.
* `tools/check_ascii.py` is irrelevant here, but note `common.wgsl` is under the
  same ASCII rule.

Minimum executable form, for the checklist: pick a value, then in this order --
`geometry.transform_for` and `pack_draw_params` raise on anything not in the
value set, `controller.py:1485` and `resource.py:733` compare against the module
constant rather than a literal, and the fixture defaults change last so a red
suite points at exactly one author.

## 5. Outward-facing names: old -> new, and where a test hardcodes them

NAMING.md 2.B/2.C is the contract table; I verified it against the tree instead
of restating it. Items where the table and the tree disagree, or where the table
is silent, are marked.

| surface | current name at `4d19774` | new (NAMING id) | verified hard-coded in | owner |
| --- | --- | --- | --- | --- |
| CLI command names | `describe nodes node representations pick select channel debug voxel_backend tab layout stats` -- **none contains a retired word** (`protocol.py:35-59`) | unchanged (B01) -- table correct, no grammar churn | `test_cli_empty_session.py:659` pins `DATA_LINES`/`REQUIRES_ASSET` agreement; `test_static_rules.py` mirrors README against `REQUIREMENT_MAP` | dev3 |
| argparse options | `--json-stdio --command --commands --load --stop-on-error --print-help` (`repl.py:31-46`) | unchanged -- table silent, and correctly so | `test_cli_empty_session.py` grammar table | dev3 |
| user-typed debug layer token | `cluster_bounds` (`protocol.py:78`, mirrored `render/channels.py:644-650`, palette `debug_overlay.py:79`) | `representation_bounds` (B03) | **26 occurrences**: `test_render_debug.py` 14 (incl. `REAL_REQUIRED_LAYERS`), `debug_overlay.py` 8, `test_render_channels.py:1319`; plus note text `debug_overlay.py:579` asserted as text | dev7 (channels/overlay) + dev3 (protocol) -- split, see 6-M6 |
| `describe` usage string | "asset detail, node summary and **cluster** summary" (`protocol.py:40`) | B24 | README grammar table mirrors it literally | dev3 |
| `representations` usage string | "representations of one node, **coarse voxel to mesh**" (`protocol.py:43`) | table silent -- and it is now **false for v4** once the sorter goes; needs a ruling alongside item 2 | README `:137` | dev3 |
| `voxel_backend` usage string | "how voxel **clusters** are drawn" (`protocol.py:49`) | B25 | README `:146` | dev3 |
| `info` reply keys | `counts.clusters`, `counts.voxel_cluster_indices`, `arrays[].name` echoing `container.ARRAY_NAMES` | B05 -- **blocked by NAMING Q2** (on-disk vs viewer vocabulary) | `test_cli_end_to_end.py:93,:101` key tuples; README `:321/:327` samples | dev3 + dev6 |
| `info` header key `builder_version` | still requested at `controller.py:829`, but `container.HEADER_DTYPE` has no such field, and `put()` (`:818-824`) **drops it silently** | B15 DELETE | any test/README sample asserting it is present fails with a missing key, not an error | dev3 |
| representation row keys | `("node","cluster","kind","label","lod_error","is_voxel","space")` (`ui/facade.py:634`, `test_cli_end_to_end.py:101,:108-109`) | `cluster` -> `representation_index` (B06/B27) | `test_cli_end_to_end.py:3183,:3334` assert **exact** key sets, so no transitional alias is expressible | dev3 + dev7 + dev5 |
| node row keys | `part`, `mesh_cluster`, `voxel_clusters` (`controller.py:1000-1002`) | DELETE / `mesh_representation` / `voxel_representations` (B07-B09/B20) | `test_core_format.py:1369`, `test_cli_end_to_end.py:1275` | dev3 + dev5 |
| `describe` reply keys | `cluster`, `cluster_summary`, `published_cluster` (`controller.py:3736-3739`) | B16, **blocked by Q7** (`representation` next to `representation_summary`) | `test_cli_end_to_end.py` 3 `published_cluster` + 2 `cluster_summary` literals | dev3 |
| summary keys | `clusters`, `voxel_clusters`, `mesh_clusters`, `parts`, `representation_labels` (`resource.py:828-830`, `:911`) | B13/B14 | `test_core_format.py` 13 hits | dev1 + dev5 |
| channel catalog key | `voxel_cluster` (`channels.py:627`) | B19 | `test_channels_synthetic.py` 2, README `:498` | dev7 |
| hierarchy bundle keys | `rep_cluster`, `clusters_own` (`facade.py:878-879`, producer `model.py:895-951`) | B28 `rep_index`, `reps_own` | **72 occurrences / 9 files**: `test_core_format.py` 26, `facade.py` 12, `model.py` 9, `hierarchy_outline.py` 4 | dev1 + dev7 + dev5 (three owners, one key) |
| notification payload | `{"node","cluster","kind"}` | B21 | `test_ui_app.py` 9 `cluster` literals | dev3 + dev7 |
| acceptance manifest keys | `"cluster"` (`visual_acceptance.py:2996`), `chosen_cluster` (`:3108`), `rep_count` (`:2994`), `parts_lost_below` (`:2570`) | C06, `parts_lost_below` **blocked by Q8** | none -- manifest is written to gitignored `cache/visual_acceptance` (`:1144`, `DEFAULT_OUT` `:47`), so this is a tool fix, not a migration | **nobody** (6-M1) |
| QSettings archive keys | `dock/state`, `dock/version`, `dock/layout_mode`, `dock/order`, `dock/visible` (`dock_manager.py:69-73`); ids `viewport:1`, `hierarchy:2`, `material:3` | unchanged (C01-C04) -- **confirmed again at this baseline**, no key or value carries a retired word | `test_ui_docks.py` | none needed |
| tab kind tokens | `tab new <hierarchy|viewport|material>` (`protocol.py:55`) | unchanged | `test_cli_end_to_end.py`, `test_ui_docks.py` | dev3 |
| error text quoting keys | `"no cluster %d in this asset (%d clusters)"` (`controller.py:3688-3698`) | B23 | text-equality assertions in `test_render_debug.py:707,823` style and CLI tests | dev3 + dev5 |

Aggregate hardcoding load (measured, whole tree, string-literal forms only):
`"cluster"` 192, `"clusters"` 74, `cluster_bounds` 26, `"part"` 78,
`"voxel_clusters"` 42, `rep_cluster|clusters_own` 55, `voxel_cluster_indices` 51,
`"space"` 41, `"mesh_cluster"` 12, `"cluster_summary"` 6, `"voxel_cluster"` 6,
`"published_cluster"` 4, `"parts"` 3, `"chosen_cluster"` 2.
**dev5 + dev6 sync burden is therefore ~560 literal edits, and the single file
carrying the most is `tests/test_cli_end_to_end.py` (~105).**

## 6. Blind spots in the round-2 split (the important section)

The split is by file ownership, which is right for merge conflicts and wrong for
duck-typed seams. 11 ownerless or cross-owner items follow, each with a
suggested owner.

| id | file / seam | why the split misses it | suggested owner |
| --- | --- | --- | --- |
| **M1** | `tools/visual_acceptance.py` (6 hits on `item.get("cluster")`, `:2971-2996`, `:3090-3143`, `:2570`) | `tools/` is assigned to nobody. It is a **consumer of the CLI reply dict**, and `.get("cluster")` returns `None` rather than raising, so after B06 the acceptance run reports a mismatch that reads like a rendering regression. `:3131` then does `int(None)` -> `TypeError` inside a check | dev5 (it is a truth table) with dev3 notified |
| **M2** | `tests/test_static_rules.py:1049, 1066, 1121, 1122` reads `row["cluster"]` from controller replies; `:1126` freezes coarse->fine | dev7 owns `test_render_*.py` and dev5 owns "truth tables", but this file is the **meta-gate that compares dev1's authority against dev3's degraded copy**. If dev5 edits it alone, the drift guard is deleted with no red signal | named jointly: dev5 edits, dev1 + dev3 approve the diff |
| **M3** | `tests/selftest.py:262-264` dotted probes `AtreeResource.cluster_summary` etc. | unassigned file; a missed rename reads as "member not exposed" so the requirement row goes RESOLVED -> PENDING **silently**. `tests/harness.py` was checked: 0 hits, safe | dev5 + dev2 (the rename tool must rewrite dotted strings, not just identifiers) |
| **M4** | `atreeviewer/core/decode.py:275-325` | unassigned. Docstrings only, but `:325` cites `cluster_summary` -- a name NAMING B16 deletes -- as the reason a material run must not be dropped. The file also owns brick/mask order rules that v4 did **not** change, so it must not enter a mechanical pass | dev8 for wording; nobody may touch its logic |
| **M5** | `atreeviewer/ui/viewport_tab.py:208`, `:1239-1248` (`_items` holds the `(node, cluster, kind)` triple; `:1240` docstring names the retired word) and its pass-through `ui/main_window.py:1442` / snapshot `:1800` | unassigned, and it is the **other half of dev7's `hierarchy_outline.py:2100 action.setData(cluster)`**. The tuple is positional, so no rename breaks it -- but `tools/visual_acceptance.py:2973` unpacks it as `for node_id, cluster, kind`, and the meaning of slot 1 changes with items 2 and 3 (index vs list position), which no owner of this file will notice | dev7 (extend ownership: `ui/facade.py` + `ui/hierarchy_outline.py` + `ui/viewport_tab.py` + the `main_window.py` wiring are one seam) |

| **M6** | the `cluster_bounds` -> `representation_bounds` token spans `cli/protocol.py:78` (dev3), `render/channels.py:644-650` (dev7), `render/debug_overlay.py:79,565-585` (dev7), `render/renderer.py:1629` (dev7), and the menu built from those names (`ui/main_window.py:333,494-517,555-605`, **nobody**) | NAMING D14 notes the menu follows the controller, but `main_window.py:515 action.setData(str(name))` and the status text at `:605` are in an unassigned file | give `ui/main_window.py` + `ui/dock_manager.py` + `ui/status_text.py` to dev7 in this round |
| **M7** | `ui/main_window.py:60`, `ui/material_editor.py:312`, `ui/dock_manager.py:152,175,379`, `ui/status_text.py:125-294`, `ui/theme.py:442-602`, `app.py:64,578`, `_deps.py:51` | these are the P4 false-positive files NAMING `1.3` says stay unchanged, and they are also unassigned -- so nobody will accidentally rename them **and** nobody will certify that they were checked. `status_text.py:221-234` and `theme.py:442-445` use `parts` as a local list; `protocol.py:268-280` too | dev2: add an explicit "verified untouched" list to the rename tool output |
| **M8** | `cli/_stub_renderer.py:332` holds a 6th `argsort(-...)`; `cli/repl.py`, `cli/__main__.py`, `core/errors.py`, `core/camera.py`, `core/t3d.py`, `render/device.py`, `render/background.py`, `render/offscreen.py`, `render/materials_gpu.py`, `ui/status_overlay.py`, `ui/icons.py` | `_stub_renderer.py` is in nobody's list yet is imported by the CLI path; its argsort is a z-order, not a ladder, so it must be *excluded*, not fixed | dev6 (owns the CLI reader side) -- one-line exclusion note |
| **M9** | pinned asset truth is stale for **all four** shipped assets, and the suite now loads the v4 set (`resource.py:44 ASSET_GLOB = "*.atree"`, one level) | measured independently by two readers: `Tree_Yoshino_Cherry_01_D.atree` v4 = `nodes 291, instances 146, clusters 177, voxel_cluster_indices 1504, bricks 51149, voxels 288735, triangles 213076, mesh_positions 151558, material_ranges 354, decode_infos 177`. `test_cli_end_to_end.py:139-153 ASSET_D` still pins `format_version 3, clusters 167, bricks 34897, voxels 198670, mesh_triangles 213065`. Other truth: A `2361/1263`, B `1573/869`, C `1235/649` | dev5, and **only after dev1+dev3 fix B0** -- the numbers are unreachable today through the product |
| **M10** | `docs/review/gen_v4_truth.py` (a 37 KB generator with 29 coarsest/finest mentions, writes `v4_truth.md` + CSV) | an unassigned, untracked script that will become the team's ground truth; it currently derives ladders from stored order and will silently disagree with the post-ruling viewer | its author (reviewer 1) + dev5 for the adoption decision |
| **M11** | v3 rejection behaviour: archived assets `assets/yoshino_cherry_01/2026.6.5/*.atree` are refused with `format version 3 is not supported, expected one of [4]` (verified for all four) | correct per the user ruling, but there is **no test** asserting the refusal message shape, and `docs/v4_gaplist.md` lists it as dev3-then-dev5 work in both orders | dev5, one test |

### 6.1 round-3 re-grade of M1-M11 (against `33abbc1`, 2026-12-13)

Statuses are the leader's three grades, written in ASCII because `tools/check_ascii.py`
rejects any byte above 0x7F in a markdown file: resolved = yuan yi jie jue, still open = reng ran
cun zai, transferred = yi zhuan yi. The table above is the round-2 statement of each blind spot
and is left untouched as history; this is its grading. Evidence and full write-ups live in
`docs/review/w3_gate.md` sections 1 and 2.

| id | status | evidence at `33abbc1` | owner now |
| --- | --- | --- | --- |
| M1 | resolved (residue moved to W3-6) | 0 retired key literals left in `tools/visual_acceptance.py`; the unpack sites read `representation_index` (`:2973`, `:2996`, `:3105-3143`); `py -X utf8 tools/_rename.py --gate` answers "gate: no actionable hits remain". The 4 probes that still read the old words are `tools/_mip_scan.py:80`, `_order_scan.py:42,157,273`, `_v4survey.py:41,259,334`, `_nvab.py:186,199` -- unassigned in round 2 as well | dev7 closed it; dev2 owns the probe residue, dev8 the two `2026.6.5` command lines in `docs/v4_gaplist.md:14,355` |
| M2 | still open, and worse than graded | the guard does not run at all: both cases error `AttributeError: 'dict' object has no attribute 'is_voxel'`, raised at `atreeviewer/core/model.py:61` through `atreeviewer/cli/controller.py:1289`/`:1293` (product-side, W3-2); `:1116` and `:1126` still freeze the retired coarse-first positions. The round-2 worry ("edited alone, the drift guard is deleted with no red signal") is now moot -- it is already silent, as an error nobody attributes to the seam | dev5 edits, dev1 fixes the product side, dev3 approves (the leader's M3 assignment does not cover this file) |
| M3 | resolved | probes renamed to `AtreeResource.node_summary` / `representation_summary` / `default_representation` (`tests/selftest.py:264`) and the member exists (`atreeviewer/core/resource.py:903`); `:122`/`:276` literals read `representations` / `lod_error` | dev5 + dev2 (assignment stands, nothing left to do) |
| M4 | resolved | 6 `cluster` hits in `atreeviewer/**/*.py`, none in `core/decode.py`; all 6 are upstream builder record names (`_fallback.py:89,96,195`, `container.py:889,898,945`) and exempt by NAMING section 7. Round-2's "must not enter a mechanical pass" held | dev8 (no wording left to fix) |
| M5 | resolved for the rename, still open as a one-line wording gap | `viewport_tab.py:208` types `List[Tuple[int, int, str]]`, `:1239-1240` says only "the outliner's `(node, representation, kind)` triples"; slot 1 means `representation_index`, not list position, and that is pinned only in NAMING 3.5. Every consumer measured this round unpacks it correctly | dev3 (one docstring line at `viewport_tab.py:1239`) |
| M6 | resolved | `grep -rn cluster_bounds atreeviewer tests tools --include=*.py` = 0; the user token is `representation_bounds` (`cli/protocol.py:93`). The 6 doc hits are the rename contract itself (`NAMING.md:358,390,492,736,1010`, `v4_gaplist.md:526`) | dev7 + dev3 (assignment stands) |
| M7 | still open (tool-side, low) | the P4 rules landed (`classify`, `tools/_rename.py:558-754`) and the markers (`KEEP_BEGIN`/`KEEP_END`, `:855-856`), but no artifact lists the files inspected and deliberately left alone; `status_text.py`, `theme.py`, `app.py`, `_deps.py` pass today only because the rule set excludes them | dev2 |
| M8 | still open (low, and narrower than graded) | the site is unchanged and is a blit z-order, not a ladder. Round-2's framing was wrong in one respect: `test_static_rules.py:1864-1879` budgets only `controller` `MEASURED_SITES`, so the stub's `argsort` was never counted -- correct behaviour, stated nowhere | dev6 (comment at the site), dev5 (one line in the budget docstring) |
| M9 | still open | the pin block is still old, and round-2's own measurement is now stale too: current D is `nodes 291, instances 146, reps 165, voxel_representation_indices 920, bricks 34853, payload 8734432, mesh_positions 151558, triangles 213076` (the 177/1504/51149/288735 figures were the previous bake, overwritten today at 16:07:40). 4 of the 10 quick failures are this block (`test_core_format.py:795-821`, `:966-992`, `:2721-2742`, `test_cli_end_to_end.py:316-350` + `:2598-2613`). The round-2 condition "only after dev1+dev3 fix B0" is satisfied -- the numbers are reachable through the product today | dev5, regenerating from the bytes hashed in `w3_gate.md` section 0, with dev4 for `tests/fixtures/**` |
| M10 | transferred | the generator is tracked (129646 B here, 111645 at `93b3663`), was rerun today, and its output carries per-file sha256+mtime+size (`v4_truth.md:67-72`) plus a hard count equation; `docs/review/bake_manifest.md` re-derives the four fingerprints from the header alone. Round-2's "will silently disagree with the post-ruling viewer" is now a documented truth rather than a risk | reviewer1 as author; dev5 still owns the adoption decision |
| M11 | still open | no fixture can produce the case (`tests/fixtures/synth_atree.py:1981-1983` refuses any format but 4), the two refusal tests use 2 and 1 with substring pins (`test_core_format.py:2666`, `test_cli_end_to_end.py:4073-4075`), and the sentence is duplicated in three places (`container.py:328`, `_fallback.py:671`, `docs/FORMAT.md:1383`) with zero assertions. Round-2's quoted message text is out of date: the shipped wording is `format version 3 is not supported, this build reads format 4` | dev4 (fixture) + dev5 (assertions); `w3_gate.md` section 4 is the paste-ready proposal |

Two additions this grading forced, both new since round 2 and neither covered by any assignment:
**W3-1** the fallback oracle sorts the ladder by descending `lod_error`
(`atreeviewer/cli/_fallback.py:1241-1258`) while the shipped reader returns stored order
(`atreeviewer/core/model.py:638-656`), `SAME_ORDER=False` measured on node 5 of D, and
`FallbackParityTest` never compares order (`tests/test_cli_end_to_end.py:4366-4367`); and **W3-3**
`controller.metrics()` (`:4040-4090`) does not publish `items`/`draws`/`vertices`/`indices`/
`voxel_fallbacks`/`voxel_refused_ranges`, so the acceptance gate has no structural evidence lane.
Both are in `docs/review/w3_gate.md` section 2 with owners.

## 7. Minimum verifiable command set (paste-ready after merge)

Order matters: 7.1 is the build gate, 7.2-7.6 are the completeness gates, 7.7 is
the behavioural gate.

```
# 7.1 static gates (must stay green; .md files are included in the ASCII rule)
py tools/check_ascii.py
py tools/check_py310.py
py -m pytest tests/test_static_checks.py -q

# 7.2 the part_index hole: field reads must be gone (today 8 -> target 0)
grep -rnE 'instances\["part_index"\]' atreeviewer tests --include=*.py
# derived names that only existed to serve it (today 19 -> target 0,
# plus every caller of .parts())
grep -rnIE 'mesh_owner_part|owner_part|_part_ids|part_of_mesh_cluster|SPACE_PART' atreeviewer tests tools --include=*.py
# remaining bare "part_index" mentions (today 18) are historical prose in
# _fallback.py, container.py:9 and synth_atree.py:161 -- keep, do not chase to 0

# 7.3 outward keys must not carry the retired vocabulary (today 322 -> target 0,
# excluding docs/*.md)
grep -rnE '"(cluster|clusters|mesh_cluster|voxel_clusters|voxel_cluster|published_cluster|chosen_cluster|cluster_summary|rep_cluster|clusters_own|parts)"' atreeviewer tests tools --include=*.py
# the user-typed debug token (today 28 across code+tests+README+CONTRACT)
grep -rnE 'cluster_bounds' atreeviewer tests tools README.md docs/CONTRACT.md

# 7.4 positional ladder reads must be gone or justified (today 24; the residue
# must be mip-band and histogram code only, see section 2 "Non-issues")
grep -rnIE 'argsort\(-|reps\[0\]|reps\[-1\]|rows\[0\]|rows\[-1\]|entries\[0\]|== len\([a-z]+\) - 1' atreeviewer tools

# 7.5 one space vocabulary, fail-closed (today 31 bare literals in atreeviewer,
# 68 in tests+tools; target is the two SPACE_ constants only -- today 6 hits)
grep -rnE '"(part|assembly)"' atreeviewer tests tools --include=*.py
grep -rnE 'SPACE_(PART|REPRESENTATION|ASSEMBLY)' atreeviewer

# 7.6 the two independent readers must still agree on the shipped asset (today True)
py -c "import atreeviewer.cli._fallback as F; from atreeviewer.core.container import parse_header, ARRAY_NAMES, HEADER_SIZE; r=F.FallbackResource.load('assets/yoshino_cherry_01/Tree_Yoshino_Cherry_01_D.atree'); h=parse_header(open('assets/yoshino_cherry_01/Tree_Yoshino_Cherry_01_D.atree','rb').read()[:HEADER_SIZE]); print(dict(zip(ARRAY_NAMES,[int(x) for x in h.counts]))==r.counts)"

# 7.7 behavioural gate, smallest set that proves round 2 (needs B0 fixed)
py -m atreeviewer.cli --command "load assets/yoshino_cherry_01/Tree_Yoshino_Cherry_01_D.atree; info"
py -m atreeviewer.cli --command "load assets/yoshino_cherry_01/Tree_Yoshino_Cherry_01_D.atree; representations 4"
py -m atreeviewer.cli --command "load assets/yoshino_cherry_01/Tree_Yoshino_Cherry_01_D.atree; describe 4 1; pick 4 0; node draw 4; render 64 64 cache/tmp/r2.png"
py -m pytest tests/test_core_format.py tests/test_cli_end_to_end.py tests/test_static_rules.py -q
py tests/selftest.py            # RESOLVED count must not drop versus the pre-round note
# acceptance steps that the rename touches: 02 = outliner badge/tooltip,
# 03 = selection, 04 = the representation menu on a multi-representation row.
# `--only` takes step IDS (visual_acceptance.py:880, STEPS at :826), and the
# compared set is BASELINE_SUBSET at :272. Add --allow-offscreen only to debug:
# it never signs off (`:882-883`).
py tools/visual_acceptance.py --only 02,03,04 --update-baseline   # only after the badge ruling (Q10)
```

Every "today N" above was measured at `4d19774` by running that exact command, so
a post-merge number that is not the target is a missed site, not a wording problem.

### 7.1 the same commands re-measured at `33abbc1` (round 3)

Run again verbatim after the merge; the target column is unchanged and every command
below returned its target or is explained:

| command | at `4d19774` | at `33abbc1` | target | reading |
| --- | --- | --- | --- | --- |
| 7.2a `instances["part_index"]` | 8 | **3** | 0 | not 0, and not harmless prose: the 3 hits are `tests/test_core_format.py`, whose mesh-sharing cases are 4 of the 10 quick failures -- see M9/W3-4 cause 1 |
| 7.2b derived names | 19 | **16** | 0 | all 16 are inside the rename tools themselves (`tools/_rename.py`, `tools/_apply_naming.py`), which must keep them to do their job; **target for the product tree is met at 0** |
| 7.2c bare `part_index` mentions | 18 | **30** | keep | grew because the historical prose was extended by this merge; still zero field reads outside those 3 test lines |
| 7.3a retired key literals | 322 | **57** | 0 | split `atreeviewer=0 tests=2 tools=55`. The 2 test hits are `test_cli_end_to_end.py:4360-4361`, `assertNotIn("parts", ...)`, i.e. the guard asserting absence -- correct usage, keep. The 55 are `tools/_rename.py` 33 + `tools/_apply_naming.py` 15 (the rename tools must keep them) + **7 in the 4 legacy probes of W3-6**: `_v4survey.py` 2, `_order_scan.py` 2, `_nvab.py` 2, `_mip_scan.py` 1 |
| 7.3b `cluster_bounds` in `.py` | 28 | **0** | 0 | met. The 6 doc hits are the rename contract itself (`NAMING.md` x5, `v4_gaplist.md:526`); `__pycache__/*.cpython-314.pyc` also matches and is stale byte-code, not source |
| 7.4 positional ladder reads | 24 | **15** | justified | 2 `argsort(-` (`controller.py:3736` histogram top-8, `_stub_renderer.py:332` blit z-order = M8), the rest are first-element-of-a-sorted-array reads (`container.py:685,690,691`) or prose in `ui/facade.py:785,946,2435,3205` explaining why position is *not* used. One live exception: `_fallback.py:1247` is the stale justification behind W3-1 |
| 7.5 `"(part|assembly)"` literals | 45 (31+68 across a wider set) | **45** (`atreeviewer=11 tests=15 tools=19`) | the two SPACE_ constants | unchanged, so the space vocabulary is **not** finished; `SPACE_(PART|REPRESENTATION|ASSEMBLY)` has 16 hits, i.e. the constants exist and are used, but the literals did not go away. Round 2 graded this P2 and the grading still stands |
| 7.6 two readers agree on counts | True | **True** | True | header/array-table parity holds -- and it holds only for *counts*; W3-1 is the order divergence this probe cannot see |

Two commands in the block above are **not runnable on this machine**, which round 2 should have
flagged: `py -m pytest ...` (7.1 third line, 7.7 fourth line) fails with `No module named pytest`
(`py -m pytest --version`, verified at `33abbc1`). The equivalents are
`py tests/selftest.py --quick` and `py tests/selftest.py --suite core_format --suite cli_end_to_end
--suite static_rules` (`--suite` matches module-name substrings, `tests/selftest.py --help`).

Selftest tiers to require: the static tier (7.1), the CLI quick tier
(`test_cli_empty_session.py` + `test_cli_end_to_end.py` quick subset), and the
`--full` tier at least once post-merge, because
`test_static_rules.py:1869-1877` budgets **one `argsort`** on the frame path --
deleting dev1's sorter changes that measured budget, so a budget test is part of
the acceptance set, not a curiosity.

## 8. Uncovered by this pass, and what blocks the team

* Not run: the full test suite. With `B0` open, every asset-backed test errors for
the same unrelated reason, so a run would not separate naming damage from the load
crash. Nothing in this checklist may be read as "tests pass".
* Not measured: whether the ruling "LOD0 = finest" changes any pixel. The badge
and menu text change for sure (`02_hierarchy_outliner.png` is a compared baseline),
but the frame baselines depend on which level the default picks, which depends on
Q1 and item 2 landing together.
* Not auditable yet: `docs/CONTRACT.md` rulings 10.1 / 10.2 / 9.2 key lists (518 KB,
must be grepped, and dev2's D18 leaves "one owner, TBD"). Somebody must own that
file in this round or the frozen-key tests and the new keys disagree by design.
* **Blocking decisions before any member starts coding** (all inherited from
NAMING 6, none invented here): Q1 (the space value -- highest fan-out, item 4),
Q2 (`ARRAY_NAMES` in `info` -- blocks B05 and dev3+dev6 concurrently),
Q7 (`describe` key spelling -- changes README samples), Q8 (`parts_lost_below` --
the only persisted schema touch), Q10 (badge text -- invalidates a pixel baseline),
and the order ruling itself (item 2: stop sorting, or keep sorting).
* **Blocking defect**: `B0`. Until the 5 reads in 1.1 are gone, no line of items
2, 3, 5 or 7 can be verified through the product, only through the oracle.
* Sequencing hazard worth one sentence: items 1.1 (dev1+dev3), 3 (dev1+dev3+dev6+dev7)
and 4 (dev1+dev3+dev7) each cross owners, so a per-file split cannot be merged
incrementally -- each of those three needs a single joint commit or a shared branch.
