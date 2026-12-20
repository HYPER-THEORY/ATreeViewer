# NAMING.md -- the `representation` terminology contract

Status: **adjudicated and binding.** Round 1 proposed it; the user ruled on Q1..Q10
and this revision writes those rulings back. Implementation members follow this
table; nothing here is applied to product code yet, and the rename itself runs as
the serial pass described in section 5 rule 6.

Record status: this document quotes the forensic reports of the rename waves, and that
tree (`docs/review/`, plus `docs/v4_gaplist.md` and `docs/order_impact.md`) was retired on
2026-12-14 and is readable in git at commit `c8ed955`. It also cites test files that no
longer exist -- `tests/test_ui_app.py` was retired on 2026-12-15. Those citations are the
provenance of a ruling, not a pointer to a present file; the binding lexicon itself, the
gate rows and `tools/_rename.py` are unchanged by either retirement.

Scope: retire the viewer terms `part` and `cluster` completely and replace them with
`representation`, with no backward compatibility. This covers code identifiers, CLI
command and argument tokens, JSON keys, the on-disk array and record field names the
viewer uses to address those bytes, the keys already written to disk by the window
layout and the acceptance manifest, user-visible copy, and the wording of
`README.md` and `docs/`.

Evidence base: re-measured on `dev/2` at `4d19774` (main at that commit still held the
pre-rename container, oracle and synthetic writer, and `docs/FORMAT.md` before the port)
with the interpreter `py`. The round 1
figures were taken at `c04c55f` and are superseded; section 4 carries the current
ones. The machine-readable version of that measurement is `tools/_rename.py`, the
dry-run scanner added with this revision (section 5 rule 5, gate G4).

Rulings applied, in one line each. Section 6 records the wording and where it landed.

* Q1 the first coordinate space is **`local`**, not `part` and not `representation`,
  and an unknown space value now raises instead of falling through.
* Q2 **on-disk names change too**: `ARRAY_NAMES`, the dtype-table keys and the dtype
  field `mesh_cluster_index` follow this table. Bytes stay located by position;
  `docs/FORMAT.md` keeps the builder's names as the authority on what the bytes mean.
* Q3 the full owner list is accepted, with a measured cost (section 3.3).
* Q4 the owner-instance semantic change is accepted and recorded as a contract.
* Q5 multi-key fallback readers are **deleted**, not renamed.
* Q6 the `pick` grammar token is unchanged; only its documentation moves.
* Q7 the `describe` reply's top-level key for the addressed row is `representations`.
* Q8 `parts_lost_below` becomes `rows_lost_below`, and the manifest gets no version field.
* Q9 `voxel_label` / `mesh_label` stay byte for byte; the number they print becomes
  the LOD index, LOD0 finest.
* Q10 the outliner badge keeps its index: `vox 7` stays (no hash), because `pick` takes an index.

--------------------------------------------------------------------------------
## 1. Terminology boundary

### 1.1 What a representation is

A **representation** is one geometric form that a node can be displayed as. It is
exactly one row of the file's representation table (the row the builder's source
declares as `PackedRepresentation`), and it is one of two kinds:

* a **mesh representation** -- the exact source surface, `lod_error == 0.0`,
  carrying triangles, indexed by `node.mesh_representation_index`;
* a **voxel representation** -- one LOD level, `lod_error == voxel size`,
  carrying bricks and voxels, reached through the node's
  `[voxel_index_offset, voxel_index_offset + voxel_index_count)` span of
  `voxel_representation_indices`.

What to call the thing when the sentence is about *the builder's packaging record in
the file* rather than about a drawable form: **the representation row**, or
**the packaged row** when the emphasis is that the builder assembled it. Never
`part row`, never `cluster row`, and never a new third noun. The record is the same
object in both registers; only the sentence's subject differs, so one name carries
both and `docs/FORMAT.md` section 4 headings do the quoting work (W2).

Two names must not be collapsed:

* the **representation** is the record; its **representation index** is its row
  number in the table;
* a **`RepresentationId`** is a *pick*: the pair (node, representation) plus the
  kind, label and LOD error that this pairing carries. The class name is already
  correct and does not change; only its `cluster` field does.

`RepresentationId` stays the only object that crosses a layer boundary as a pick,
and it stays non-iterable (contract 10.1), so `for part in rep` remains a
`TypeError` -- the loop variable in that sentence also loses the retired word.

### 1.2 The neighbouring concepts, and what does NOT change

| term | keeps its name | why |
| --- | --- | --- |
| `node` | yes | a BVH node; owns 0..1 mesh representations and 0..N voxel representations |
| `instance` | yes | the file still stores `PackedInstance` (52 bytes: 3x4 transform + max_scale); a leaf node names one |
| `brick` | yes | a 4x4x4 group of voxels *inside* one voxel representation; independent of packaging |
| `material`, `material_range`, `decode_info` | yes | unchanged roles; a material range is a run of elements of one representation |
| `element` | yes | the draw unit of a representation: one triangle for a mesh, one brick for a voxel |
| `subtree`, `mip`, `lod_error`, `bounds`, `lod_sphere` | yes | structural, unrelated to packaging |

The one rule that survives verbatim in meaning and changes only in words:
a leaf node's representations are in their own space and must be pushed through the
node's instance transform; an internal node's voxel representations are assembly
space proxies and must be drawn with an identity transform.

### 1.3 What `part` meant, and what replaces each meaning

`part` was the builder's identity for one source mesh that many instances share. The
shipped `PackedInstance` has no `part_index`, so the file no longer names parts at all. The
surviving viewer uses of the word decompose into four distinct things, and each gets
its own name rather than one overloaded replacement:

| old meaning | example today | new name |
| --- | --- | --- |
| (P1) the source-mesh identity of a mesh representation | `part_of_mesh_cluster(c)`, `instances["part_index"]`, `node_summary["part"]`, `summary["parts"]`, `HierarchyIndex.mesh_owner_part` | **deleted.** Reconstructed as the set of nodes that reference the representation: `representation_nodes(index)` and `representation_owner_node(index)` (section 3.3) |
| (P2) the coordinate space a representation's own vertices live in | `SPACE_PART = "part"`, `cluster_space(...) -> "part"`, `pack_draw_params(space="part")` | `SPACE_LOCAL = "local"` (Q1), plus a refusal of any other value (rule P2-reject below) |
| (P3) the fixture-side grouping of one mesh plus its voxel levels | `AtreeBuilder.add_part(mesh, voxels)`, `builder.parts`, `add_instance(part_index, transform)` | **deleted.** The grouping already exists as `node.mesh_representation_index` plus the node's voxel span, which is what `add_node` writes |
| (P4) the bare English word ("the part of the file that ...", "apart", "partial", "partition", "parts of a split string") | most of `status_text.py`, `theme.py`, `dock_manager.py`, `_deps.py`, `protocol.py` | **unchanged.** Not a hit; never renamed mechanically |

(P2-reject, from Q1.) The space string is a closed set of exactly two values, and every
place that decides or consumes it refuses a third one. The rename and the refusal landed
in one commit, as this ruling required:

* `atreeviewer/render/geometry.py:91-93` is the lane table -- `DRAW_SPACE_LOCAL`,
  `DRAW_SPACE_ASSEMBLY`, `DRAW_SPACE_LANES` -- and `normalize_draw_space` (`:842-858`)
  raises `GeometryUploadError` with "draw space %r is not one of %s, so it has no lane 21
  value and no transform rule" on anything outside it. The silent default that used to be
  `view[21] = 1 if str(space) == "assembly" else 0` is gone; lane 21 and
  `DRAW_PARAMS_LANES` did not move.
* The `getattr(geo, "space", "part")` read that guessed a space is gone with the fallback
  value: `render/geometry.py:upload` (`:1352`) normalizes the member as a `GpuGeometry` is
  built and `transform_for` (`:1484`) does the same on the pack path, so an absent or
  misspelled space raises instead of selecting a lane.
* `atreeviewer/core/model.py::HierarchyIndex.space_name` (`:636-658`) still refuses an
  unreferenced row, and `render/geometry.py::transform_for` still refuses an unreadable
  space. Those two are the behaviour this ruling was written to make universal; no `else`
  branch survives on the space path.
* `atreeviewer/cli/_fallback.py:_check_hierarchy` reports the two tokens at `:1221`, so the
  degraded reader cannot disagree with the core one about what space a row is in -- the
  parity rule dev6 set at `4625d26`.

One assertion per site, with a synthetic row whose space is neither value: a test that
`pack_draw_params(space="asembly")` raises, not one that it returns lane 21 == 0.

(P4) is the reason section 5 forbids a blind `s/part/representation/`. `tools/_rename.py`
now classifies rather than guesses, on `4d19774`: **321 action hits on `part` runs in
41 files (301 distinct lines)**, against **92 `keep:english` hits on `part` runs in 45
files** (162 `keep:english` hits over both words, in 43 files) and 292 kept hits overall
on `part`. The action split is 66 identifiers, 59 space values, 25 symbol deletions, 27
JSON keys, 14 dtype names, 9 user-visible messages, 4 archive keys, 2 hidden identifiers,
1 compat reader, and 114 comment/docstring/prose rewrites. Round 1 reported 401 `part`
action hits by hand; the difference is reclassification, not less work -- a bare `parts`
local in a status builder is P4 rather than a deletion, and the scanner now says so
instead of guessing.
One review class is worth naming:
`parts` inside a *test function name* can be English (`test_ui_app.py:1611`
`test_shutdown_is_idempotent_and_tolerates_missing_parts` is about Qt objects, not
representations), so it is reported rather than auto-dropped, and a human decides per
name. That is the whole difference between this scanner and a sed.

### 1.4 Two registers, so the long word does not rot the code

`representation` is long. One register is mandated for anything a reader outside the
defining file can see, and a short register is permitted only inside a function body.

* **Canonical (mandatory)** -- public method names and parameters, dataclass and
  numpy dtype field names, JSON keys, CLI tokens, module-level constants, WGSL
  struct fields, names appearing in an error or status string:
  `representation`, `representations`, `representation_index`, `representation_count`.
* **Short (permitted only for function-local bindings and for the existing
  `rep_*` key family)** -- `rep` for one `RepresentationId` (already the house
  style), `rep_index` for one integer row.
* Never: `reps` as a public name, `rid`, `geom`, or any spelling that hides which of
  the two the value is.

Concretely: `HierarchyProjection.rep_cluster` becomes `rep_index` (it is already in
the `rep_` family, beside `rep_kind`), while `AtreeResource.cluster(index)` becomes
`representation(index)` and not `rep(index)`.

### 1.5 Builder-native names: the wording convention for FORMAT.md

`docs/FORMAT.md` describes a file that the builder emits, and the builder's C++
source names its records `PackedRepresentation`, `PackedInstance`, `PackedNode` and its
fields `meshRepresentationIndex`, `voxelIndexCount`. The viewer must not
acquire a second vocabulary, so the builder names are quarantined.

* **W1 -- viewer vocabulary is the subject.** Every sentence about what the viewer
  stores, returns, draws or refuses uses `representation`. A builder-native name is
  never the subject of a claim about viewer behaviour.
* **W2 -- one parenthetical per structure.** Each structure section of FORMAT.md
  section 4 opens with the viewer name and one quoted source symbol, in exactly this
  form:

  `### Representation record (56 bytes; builder source name: `PackedRepresentation`)`

  After that heading the section uses `representation` only.
* **W3 -- builder prose needs a marker.** A sentence that must report the builder's
  own wording or its own file is prefixed `as the builder names it,` and the foreign
  identifier is backticked. Example:
  `as the builder names it, `voxelIndexCount` is ordered "fine to coarse: LOD0 is the
  finest" (AssemblyTreeResources.h).`
* **W4 -- camelCase means "not our API".** A backticked camelCase identifier is by
  convention a builder source symbol. Every viewer symbol is snake_case. This makes
  the two sets visually disjoint, so a reader never mistakes `PackedInstance` for a
  python name.
* **W5 -- the retired space word appears once, and the space itself is `local`.**
  `docs/FORMAT.md` section 6 is already titled "Spaces: what a representation lives
  in" at `1d55246`; keep that heading (it is better than the round 1 proposal, because
  it states the question rather than a name). Its builder debt stays as one marked
  sentence: `as the builder names it, the first space is "part space"`. No other
  occurrence of that phrase survives in the viewer tree, and no viewer-facing value is
  spelled `part` after this change (Q1: the value is `local`).
* **W6 -- `docs/CONTRACT.md` and `docs/ARCHITECTURE.md` are viewer documents.** They
  get no W2/W3 allowance: they use `representation` everywhere, and cite the builder
  only through a pointer to FORMAT.md.
* **W7 -- this table is the only place that lists both spellings.** Members must not
  add a second glossary to their own document, and `NAMING.md` is not duplicated into
  FORMAT.md.
* **W8 -- a renamed on-disk name is still located by position (Q2).** `ARRAY_NAMES`,
  the dtype-table keys and the record field names in `container.py`, `_fallback.py` and
  `synth_atree.py` are viewer names for byte ranges; the bytes never move, and no
  reader looks a section up by its printed name. `docs/FORMAT.md` section 3 stays the
  authority for what the builder's `kArrayNames` order means, and where this contract
  renames a name that also appears there, FORMAT.md carries both: the builder's name as
  the definition, the viewer's name as the alias. That is why the element-size
  assertions (`ARRAY_ELEMENT_SIZES[4] == REPRESENTATION_DTYPE.itemsize == 56`) carry the
  builder's width rather than a remembered one.

--------------------------------------------------------------------------------
## 2. Mapping tables

Row count: 190 entries (A: 127, B: 34, C: 9, D: 20), counted from the tables at
`4d19774` after the Q1..Q10 pass added A91b and C06b. "old -> new"; DELETE means the
name disappears with no replacement in the same table.

### 2.A Identifiers (types, functions, methods, fields, variables, constants)

core/container.py (dev3 owns this file; listed because the names are shared, and
because Q2 ruled that the on-disk names change with them):

| id | old | new |
| --- | --- | --- |
| A01 | `ARRAY_NAMES[4] == "clusters"` | `"representations"` (Q2, not a proposal any more) |
| A02 | `ARRAY_NAMES[3] == "voxel_cluster_indices"` | `"voxel_representation_indices"` (Q2) |
| A03 | `CLUSTER_DTYPE` | `REPRESENTATION_DTYPE` |
| A04 | `CLUSTER_FLAG_VOXEL` | **no constant replaces it**: the representation row carries a `type` field instead of a flag bitmask, `REPRESENTATION_TYPE_MESH` 0 and `REPRESENTATION_TYPE_VOXEL` 1 (`container.py:1167-1168`) |
| A05 | `__all__` entries for A03/A04 | `REPRESENTATION_DTYPE` plus the `REPRESENTATION_ARRAY` and two `REPRESENTATION_TYPE_*` entries that replace the flag constant, kept sorted (they are at `container.py:1213-1217`) |
| A06 | `NODE_DTYPE` field `mesh_cluster_index` | `mesh_representation_index` (Q2). Byte offset 60 in the 76 byte node record is unchanged, and so is `ARRAY_ELEMENT_SIZES[2] == NODE_DTYPE.itemsize == 76` |
| A07 | `array_dtypes()` dict keys, and the `views["clusters"]` / `views["voxel_cluster_indices"]` subscripts that read them | follow A01/A02 -- this is the coupling that breaks the oracle if it moves alone (section 4 coupling report) |
| A08 | comments and docstrings: "per cluster strides keep working", "one cluster", the `attribute_dtype` docstring | representation wording. Out of the rename: `HEADER_DTYPE` field names (`counts`, `mesh_sphere`, ...) and the `ARRAY_ELEMENT_SIZES` values carry no retired word, and `builder_version`, `max_cluster_bricks` and the tail pad are already gone at `9a0f03b`, so this contract has nothing left to say about them |

core/model.py:

| id | old | new |
| --- | --- | --- |
| A09 | `SPACE_PART = "part"` | `SPACE_LOCAL = "local"` (Q1). The value, not a synonym: `"representation"` was the round 1 proposal and was rejected |
| A10 | `SPACE_ASSEMBLY = "assembly"` | unchanged |
| A11 | `RepresentationId.cluster` (field) | `RepresentationId.representation_index` |
| A12 | `Geometry.cluster` (field) | `Geometry.representation_index` |
| A13 | `Geometry.space` values | follow A09; field name unchanged |
| A14 | `HierarchyIndex.clusters` | landed as `HierarchyIndex.representation_rows`, not `.representations` -- that name is the per-node id list (`A26`) and the payload's own array label for slot 4, so the row table needed its own noun. Section 9.3 |
| A15 | `HierarchyIndex.cluster_count` | `HierarchyIndex.representation_count` |
| A16 | `HierarchyIndex.voxel_cluster_indices` | `voxel_representation_indices` |
| A17 | `HierarchyIndex.cluster_is_voxel` | `representation_is_voxel` |
| A18 | `HierarchyIndex.cluster_space` | `representation_space` |
| A19 | `HierarchyIndex.cluster_owner_nodes` | `representation_owner_node` (scalar int64, -1 when unreferenced; Q3) |
| A20 | `HierarchyIndex.mesh_owner_instance` | `representation_owner_instance` (Q4) |
| A21 | `HierarchyIndex.mesh_owner_part` | DELETE (no such accessor in the shipped model) |
| A22 | locals `owner_part`, `part` in `__init__` | DELETE |
| A23 | `HierarchyIndex.__init__(nodes, clusters, instances, voxel_cluster_indices)` | `(nodes, representations, instances, voxel_representation_indices)` |
| A24 | `HierarchyIndex.space_name(cluster)` | `space_name(representation_index)` |
| A25 | `HierarchyIndex.node_voxel_clusters(node)` | `node_voxel_representations(node)` |
| A26 | `HierarchyIndex.representations(node)` | unchanged (already correct) |
| A27 | `HierarchyIndex._fill_voxel_space` | unchanged name; its two error strings change (D08) |
| A28 | `HierarchyProjection.rep_cluster` | `rep_index` |
| A29 | `HierarchyProjection.rep_kind`, `REP_*`, `REP_KIND_NAMES` | unchanged |
| A30 | `HierarchyProjection.clusters_own` | `reps_own` |
| A31 | `HierarchyProjection.clusters_subtree` | `reps_subtree` |
| A32 | `HierarchyProjection.cluster_triangles` | `representation_triangles` |
| A33 | `HierarchyProjection.cluster_voxels` | `representation_voxels` |
| A34 | `HierarchyProjection.cluster_bricks` | `representation_bricks` |
| A35 | `HierarchyProjection.cluster_elements` | `representation_elements` |
| A36 | `HierarchyProjection.cluster_is_voxel` | `representation_is_voxel` |
| A37 | `HierarchyProjection.__init__(nodes, clusters, voxel_cluster_indices=None)` | `(nodes, representations, voxel_representation_indices=None)` |
| A38 | `HierarchyProjection._build_cluster_arrays` | `_build_representation_arrays` |
| A39 | `HierarchyProjection._build_representatives(..., clusters, ...)` | `(..., representations, ...)` |
| A40 | `HierarchyProjection._voxel_flat(voxel_cluster_indices, ...)` | `(voxel_representation_indices, ...)` |
| A41 | module docstring: "what clusters a node owns, what space a cluster lives in", "a part's mesh clusters" | representation wording (D01) |
| A42 | `voxel_label` / `mesh_label` | names unchanged; the `rank` parameter of `voxel_label` becomes `lod_index` (Q9) -- **landed** at `model.py:voxel_label` (`:1318`), which reads `def voxel_label(node, lod_index, lod_error)`; the six locals still spelled `rank` are dev3's `facade.py` and dev5's `test_core_format.py`, deferred as W-POLICY-A42; formats in D02/D03 |

core/resource.py:

| id | old | new |
| --- | --- | --- |
| A43 | `AtreeResource.clusters` | `.representation_rows` -- landed as this name, not `.representations`: `representations(node)` is the per-node id list (A26) and `representations` is also the shipped array label of slot 4, so the table needs its own noun (9.3) |
| A44 | `AtreeResource.voxel_cluster_indices` | `.voxel_representation_indices` |
| A45 | `cluster_count()` | `representation_count()` |
| A46 | `node_mesh_cluster(node)` | `node_mesh_representation(node)` |
| A47 | `node_voxel_clusters(node)` | `node_voxel_representations(node)` |
| A48 | `cluster(index)` | `representation(index)` |
| A49 | `_check_cluster(cluster)` | `_check_representation(index)` |
| A50 | `cluster_space(cluster)` | `representation_space(index)` |
| A51 | `is_voxel_cluster(cluster)` | `is_voxel_representation(index)` |
| A52 | `instance_of_cluster(cluster)` | `representation_owner_instance(index)` (Q4) |
| A53 | `part_of_mesh_cluster(cluster)` | DELETE; see A54/A55 |
| A54 | (new) | `representation_owner_node(index)` -- section 3.3 |
| A55 | (new) | `representation_nodes(index)` -- section 3.3 |
| A56 | `decode_info(cluster)` | `decode_info(representation_index)` (parameter only) |
| A57 | `material_ids_of_cluster(cluster)` | `material_ids_of_representation(index)` |
| A58 | `_material_ranges_of(cluster)` | `_material_ranges_of(index)` |
| A59 | `geometry(cluster)` | `geometry(index)` |
| A60 | `_cluster_attribute_dtype` | `_representation_attribute_dtype` |
| A61 | `_decode_mesh_cluster` | `_decode_mesh_representation` |
| A62 | `_decode_voxel_cluster` | `_decode_voxel_representation` |
| A63 | `_geometry_cache` (keyed by cluster id) | key name in comment -> `representation_index`; dict name unchanged |
| A64 | `transformed_positions(node, cluster)` | `(node, representation_index)` |
| A65 | `assembly_bounds(node, cluster)` | `(node, representation_index)` |
| A66 | `cluster_summary(rep)` | `representation_summary(rep)` |
| A67 | `_part_ids()` | DELETE |
| A68 | `representation_dict(rep)` | unchanged name; keys in B06 |
| A69 | `_check_decode_infos(clusters, decode_infos)` | `(representations, decode_infos)` |
| A70 | `from .model import SPACE_PART` | `SPACE_LOCAL` |
| A71 | `AtreeResource.builder_version` property, and `summary()["builder_version"]` | DELETE. Confirmed dead at `4d19774`, not hypothetical: the shipped header has no such field, so the property raises `AttributeError` on first call (resource.py:175-177 and :760 as they stood there; both are gone from the merged tree). It joins A21/A67 as a load-path break, see section 4 |
| A72 | module docstring "one Geometry per cluster; clusters are shared between sibling nodes of the same part" | "one Geometry per representation; a representation is shared between the sibling leaves that reference it" |

core/decode.py: docstring prose only (`cluster decode info`, `cluster's first
triangle or brick`, `cluster_summary`). No identifier.

cli/controller.py:

| id | old | new |
| --- | --- | --- |
| A73 | `cluster_summary(cluster)` | `representation_summary(index)` |
| A74 | `_cluster_summary(cluster)` | `_representation_summary(index)` |
| A75 | `_cluster_lod_error(cluster)` | `_representation_lod_error(index)` |
| A76 | `_cluster_space(cluster)` | `_representation_space(index)` |
| A77 | `_picked_cluster(node)` | `_picked_representation(node)` |
| A78 | `chosen_cluster(node)` | `chosen_representation(node)` |
| A79 | `available_channels(cluster=None)` | `available_channels(representation_index=None)` |
| A80 | `default_cluster` (local) | `default_rep_index` |
| A81 | `part` local + `resource.part_of_mesh_cluster` call at `node_row` | DELETE (P1) |
| A82 | `published_cluster` (local and reply key) | `published_representation` |
| A83 | `describe` key `cluster` / `cluster_summary` | B13/B14 |

cli/protocol.py: `COMMANDS` description strings and `DEBUG_LAYERS` are B/D items;
the local `parts`/`part` in the command splitter are P4 and stay.

cli/_fallback.py (dev6 owns this file; names must match core):

| id | old | new |
| --- | --- | --- |
| A84 | `FallbackResource.clusters` | `.representations` |
| A85 | `voxel_cluster_indices` | `voxel_representation_indices` |
| A86 | `cluster_count` | `representation_count` |
| A87 | `node_voxel_clusters` | `node_voxel_representations` |
| A88 | `part_of_mesh_cluster` | DELETE, with `representation_owner_node` added (Q3) |
| A89 | `instance_of_cluster` | `representation_owner_instance` |
| A90 | `_cluster_owner` / `_cluster_owner_cache` | `_representation_owner` / `_representation_owner_cache` |
| A91 | `cluster_space` / `is_voxel_cluster` / `material_ids_of_cluster` / `geometry` / `_decode_mesh` / `_decode_voxels` | the A50/A51/A57/A59 forms |
| A91b | its **own** byte table: `NODE_DTYPE` field `"mesh_cluster_index"` (:212), `CLUSTER_DTYPE` (:252 `array_dtypes()` entry, :811 `_array("clusters", ...)`), `ARRAY_NAMES` slot 3/4, and the `part_index` / `max_cluster_bricks` prose | identical new spellings as A01..A06, in the *same commit* as `container.py`. Two readers that name the same record field differently cannot cross-check: the parity test compares values it derived from two offset tables, and if only one side is renamed the comparison goes green while the oracle reads the wrong bytes. This is the coupling `tools/_rename.py` prints as `coupling [reader-oracle]` |

render layer:

| id | old | new |
| --- | --- | --- |
| A92 | `RenderItem.cluster` | `RenderItem.representation_index` |
| A93 | `_Draw.cluster` (renderer) | `_Draw.representation_index` |
| A94 | `FakeGeometry.cluster` | `FakeGeometry.representation_index` |
| A95 | `pack_draw_params(..., cluster=-1)` | `(..., representation_index=-1)`; still lane 29 (section 4 WGSL note). Shipped canonical, not the short form this row planned -- 9.4 |
| A96 | `cube_geometry(cluster=...)`, `brick_voxel_geometry(cluster=...)`, `mesh_geometry(cluster=...)` in `render/_fake.py` | `representation_index=` keyword; `DEFAULT_*` table `"cluster"` column name -> `"representation_index"` |
| A97 | `channels.cluster_is_voxel(resource, cluster)` | `representation_is_voxel(resource, index)` |
| A98 | `channels.map_presence(resource, cluster=None)`, `describe_channels`, `_vertex_capability_reason`, `available_channels`, `_used_materials` | `representation_index` parameter |
| A99 | `geometry.transform_for(resource, node, cluster)` | `(resource, node, representation_index)` |
| A100 | `geometry.GpuGeometry.cluster` | `.representation_index` |
| A101 | error strings built from `getattr(geo, "cluster", -1)` | `getattr(geo, "representation_index", -1)` (D12) |
| A102 | `debug_overlay` palette key and layer id `"cluster_bounds"` | `"representation_bounds"` (B03) |
| A103 | `voxel.py` / `voxel_compute.py` local `cluster` bindings and the docstring word "one voxel cluster" | `rep_index` / "one voxel representation" |
| A104 | `ui/facade.py::_cluster_kind(row, cluster)` | `_representation_kind(row, rep_index)` |
| A105 | `ui/facade.py::HIERARCHY_BUNDLE_KEYS` members `rep_cluster`, `clusters_own` | `rep_index`, `reps_own` (B09/B10) |
| A106 | `ui/facade.py::_bundle_materials(..., cluster_total)` | `(..., representation_total)` |
| A107 | `ui/facade.py` fallback key tuples `("space", "cluster_space")`, `("mesh_cluster", "part")` | DELETE the fallback spellings, read the one key (see 2.C rule C-note and Q5) |
| A108 | `ui/facade.py::FallbackController._new_cluster(kind)` | `_new_representation(kind)` |
| A109 | `ui/facade.py` locals `clusters`, `rep_cluster`, `cluster` | `reps_or_indices` is forbidden; use `rep_indices` |
| A110 | `ui/hierarchy_outline.py::set_row_representation(row, kind, cluster)` | `(row, kind, rep_index)` |
| A111 | `ui/hierarchy_outline.py` locals `row_cluster`, `clusters` (bundle lists) | `row_rep_index`, `rep_indices` |
| A112 | `ui/hierarchy_outline.py::representation_ref(row)` | unchanged (already correct) |
| A113 | WGSL `struct DrawParams { cluster: i32 }` in `common.wgsl` | `rep_index: i32` -- lane 29 unchanged |
| A114 | `tests/fixtures/synth_atree.py::AtreeBuilder.add_mesh_cluster(spec, space="part")` | `add_mesh_representation(spec, space="local")` (Q1 hits the default value too) |
| A115 | `add_voxel_cluster(spec, space="part")` | `add_voxel_representation(spec, space="local")` |
| A116 | `add_part(mesh_cluster, voxel_clusters)` | `add_group(mesh_representation, voxel_representations)`. Round 1 said DELETE; at `4d19774` dev4 kept the call as a *checked* fixture grouping (`self.groups`, verified against the node table in `add_node`), so the name goes and the function stays. The word `part` goes from its docstring and its three `ValueError` texts |
| A117 | `self.groups` entries `{"mesh_cluster", "voxel_clusters"}` | `{"mesh_representation", "voxel_representations"}` (the B08/B09 key pair, inside the fixture manifest) |
| A118 | `add_instance(part_index, transform)` | **already done at `f7681cb`**: `add_instance(transform)`. Listed so the next pass does not "fix" it twice |
| A119 | `world_positions(cluster)` | `world_positions(rep_index)` |
| A120 | `synth_atree.CLUSTER_DTYPE`, `CLUSTER_FLAG_VOXEL`, `cluster_space` list | A03/A04 forms; the space *values* it holds are `"part"` today and become `"local"` (Q1) |
| A121 | `synth_atree.INSTANCE_DTYPE` field `part_index` | **already deleted at `f7681cb`** (52 byte instance, and the file says so at :161). No name is needed |
| A122 | `synth_atree.NODE_DTYPE` field `mesh_cluster_index` | `mesh_representation_index` (Q2), in the same commit as A06 so `write()`/`read_back`/`verify_written` stay consistent with the reader |
| A123 | `synth_atree.ARRAY_NAMES`, `ELEMENT_SIZES` | follow A01/A02; `ELEMENT_SIZES` is the eleven-entry tuple `(1, 52, 76, 4, 56, 12, 64, 12, 4, 20, 1)` and must stay equal to `container.ARRAY_ELEMENT_SIZES` |
| A124 | `synth_atree.read_back`/`verify_written` array keys | follow A01/A02. The strings at :669, :698, :945, :1138 are dtype field reads by name -- invisible to an AST pass, listed in the scanner as `rename-dtype-name` |
| A125 | `synth_assets.py` locals `part_branch`, `part_leaf`, `branch_levels`, `cube_mesh` | `source_branch`, `source_leaf`, rest unchanged (P3 fixture names) |
| A126 | test helpers `cluster_has_brick`, `cluster_at`, `projection_cluster_table`, `EMPTY_BUILDER_CLUSTERS`, `REAL_VOXEL_CLUSTER` | `representation_has_brick`, `representation_at`, `projection_representation_table`, `EMPTY_BUILDER_REPRESENTATIONS`, `REAL_VOXEL_REPRESENTATION` |

### 2.B Outward contract: CLI tokens and JSON keys

| id | surface | old | new |
| --- | --- | --- | --- |
| B01 | CLI command names | none named after the retired terms (`describe`, `nodes`, `node`, `representations`, `pick`, `select`, `channel`, `debug`, ...) | **unchanged** -- see the note below |
| B02 | `pick` bare-number argument | documented as "a cluster id" | documented as a representation index; the grammar token stays `<index-or-label>` and the resolution order moves to prose only (Q6 accepted: no grammar change, because `test_static_rules.py` mirrors the token against README) |
| B03 | `debug <layer>` token | `cluster_bounds` | `representation_bounds` |
| B04 | `voxel_granularity` tokens | `voxel`, `voxel_brick` | unchanged |
| B05 | `info` reply, `counts`/`arrays` keys | `clusters`, `voxel_cluster_indices` | `representations`, `voxel_representation_indices`. Q2 settled the round 1 question: these keys are generated from `ARRAY_NAMES`, so the JSON follows A01/A02 and there is no "on-disk name keeps the builder spelling" carve-out. `docs/FORMAT.md` section 3 is where the builder's array order stays authoritative (W8) |
| B06 | `representations[]` row, `describe` nested rows, `pick` reply, notification payload | `cluster` | `representation_index` |
| B07 | `node_summary` key | `part` | DELETE |
| B08 | `node_summary` key | `mesh_cluster` | `mesh_representation` |
| B09 | `node_summary` key | `voxel_clusters` | `voxel_representations` |
| B10 | `node_summary` key | `voxel_levels` | unchanged (count of voxel representations; already free of the retired word) |
| B11 | `node_summary` key | `representations`, `representation_labels`, `default_representation` | unchanged |
| B12 | `node_summary` key | `space` | unchanged; its value set becomes `local` / `assembly` with A09, and any other value is refused (P2-reject) |
| B13 | `summary()` keys | `clusters`, `voxel_clusters`, `mesh_clusters` | `representations`, `voxel_representations`, `mesh_representations` |
| B14 | `summary()` key | `parts` | DELETE |
| B15 | `summary()` key | `builder_version` | DELETE (no such field in the shipped header) |
| B16 | `describe` reply keys | `cluster`, `cluster_summary`, `published_cluster` | **`representations`** (Q7 ruling, not the round 1 proposal `representation`), `representation_summary`, `published_representation`. Reading recorded: `representations` is the *top level* key of the `describe` reply (controller.py:3854) and its value stays the bare integer row, exactly as `node` beside it stays an integer; the per-row key inside `representations[]`, `pick` and the summaries stays `representation_index` (B06), and `node_summary.representations` stays the list (B11). If the ruling meant the summary dict instead, only this row and the README sample change -- say so and the pass is one line |
| B17 | `representation_summary()` keys | `cluster`, `owner_node`, `owner_instance`, `space`, `kind`, `label`, `elements`, `bricks`, `voxels`, `material_runs`, ... | `representation_index`, `owner_node` / `owner_instance` per Q3/Q4, `space` values per A09, rest unchanged. Round 1 wrote `representation` here; it now matches B06, because the plural `representations` is reserved for B16 |
| B18 | `Geometry.to_info()` keys | `cluster`, `space`, `elements`, `bricks` | `representation_index`, `space` (`local`/`assembly`), rest unchanged |
| B19 | `channel` catalog entry key | `voxel_cluster` | `voxel_representation` |
| B20 | `nodes` reply item keys | `part`, `mesh_cluster`, `voxel_clusters`, `chosen` | DELETE `part`; `mesh_representation`, `voxel_representations`, `chosen` unchanged |
| B21 | `pick`/`choose` notification payload | `{"node", "cluster", "kind"}` | `{"node", "representation_index", "kind"}` |
| B22 | `stats` reply | any `cluster*` counters | `representation*` |
| B23 | error text quoting a key name | `"no cluster %d in this asset (%d clusters)"` | `"no representation %d in this asset (%d representations)"` |
| B24 | `describe` usage string in `COMMANDS` | "asset detail, node summary and cluster summary" | "asset detail, node summary and representation summary" |
| B25 | `voxel_backend` usage string | "how voxel clusters are drawn" | "how voxel representations are drawn" |
| B26 | `FACADE_METHODS` | `load, node_ids, node_info, representations, bounds, materials, ...` | unchanged -- no retired word |
| B27 | facade `REPRESENTATION_KEYS` (the 10.1 boundary freeze) | `("node","cluster","kind","label","lod_error","is_voxel","space")` | `("node","representation_index","kind","label","lod_error","is_voxel","space")` |
| B28 | facade `HIERARCHY_BUNDLE_KEYS` | `rep_cluster`, `clusters_own` | `rep_index`, `reps_own` |
| B29 | hierarchy bundle key `material`, `rep_kind`, `mip`, `subtree_size` | unchanged |
| B30 | `describe_channels` catalog row keys | `voxel_cluster` (B19), `available`, `reason`, `code`, `group`, `label`, `name` | only B19 changes |
| B31 | `load`/`wait` reply counters | `nodes`, `clusters` | `nodes`, `representations` |
| B32 | `render` reply counters | `clusters` where present | `representations` |
| B33 | CLI `help` output | derived from `COMMANDS`, so B24/B25 fix it | unchanged mechanism |
| B34 | material preset file keys | `atreeviewer_material_preset`, `model`, `params`, `maps` | unchanged -- no retired term |

Note on B01: no CLI command is named `cluster` or `part`, so no verb is renamed. The
`pick` verb already speaks `representation`, and `representations <node>` is already
correct. Retiring the terms therefore costs zero grammar churn, which is the main
argument for `representation` as the single word.

### 2.C Persistence

Measured result: **exactly one persisted document carries the retired words**, and it
is a development artifact, not user data -- `tools/visual_acceptance.py`'s
`visual_acceptance.json` manifest (C06). The window archive, the material presets and
the pixel baselines carry none. The retire therefore needs no migration; the honest
statement is that one, plus one key rename inside a regenerable report.

Q2 moved the boundary of this section, so it is worth stating what did *not* move: an
array name is not persisted. `ARRAY_NAMES` strings appear in `info` JSON and in nothing
on disk; the `.atree` bytes are located by the position of the count in `counts[12]`, so
renaming `clusters` to `representations` changes no file that the product reads back.
The scanner's `rename-dtype-name` bucket (105 hits) is exactly this class, and it is
where a careless reader will look for a migration that does not exist.

| id | artifact | audit result | action |
| --- | --- | --- | --- |
| C01 | `dock/state` (QSettings) | opaque `saveState()` blob; it serialises objectNames, and every objectName is `tab_<id>`, `hierarchyOutline`, `viewportHost`, `materialProps*`, `mainStatus`, ... -- none carries `cluster` or a P1 `part` | no migration; no `LAYOUT_VERSION` bump *for this change* |
| C02 | `dock/layout_mode` | `tabs`, `split_h`, `split_v`, `grid` | unchanged |
| C03 | `dock/order`, `dock/visible` | `hierarchy`, `viewport`, `material` | unchanged |
| C04 | `dock/version` | `LAYOUT_VERSION = 5` | unchanged by the rename. If dev1..dev8 change what the archived geometry means, the bump is a separate decision, not a naming one |
| C05 | material preset files (`PRESET_FORMAT_KEY`, `PRESET_FORMAT_VERSION = 2`) | no retired key | unchanged |
| C06 | `visual_acceptance.json` manifest | as merged, `tools/visual_acceptance.py:step_representation` (`:4530`) writes `"representation_index"` per row (`:4595`), `"chosen_representation"` (`:4771`), `"rep_count"` (`:4593`, unchanged), the `[representation_index, kind]` pair doc (`:4570`) and `"rows_lost_below"` in `_outline_row_proof` | **all landed**, Q8 included: `parts_lost_below` became `rows_lost_below` because its `parts` means truncated outline rows (P4 wearing a domain-shaped name), which is the ruling rather than a carried-over spelling.  Nothing reads the old key; the manifest is regenerated by `py tools/visual_acceptance.py` |
| C06b | manifest version field | **none added** (Q8). The manifest has never carried a version key and no archived copy has to survive this change, so bumping the schema would be inventing a compatibility problem. If the leader later wants one, it is a separate ruling and it is `manifest_version`, not a naming matter |
| C07 | `tools/pixel_baseline/*.png`, `tests/cache/debug_font_atlas.png` | filenames free of the retired words | unchanged |
| C08 | picked representation, selection, draw set | held in memory only (`Selection`, `_chosen`), never archived | unchanged |

Rule C-note (Q5 accepted: **delete, do not rename**). A reader that accepts a second
spelling is a compatibility shim, and the ruling "no backward compatibility" extends to
names, so these tuples collapse to the single new key rather than becoming a tuple of two
new spellings. Measured, the set is small and it is fully enumerated here -- the scanner
found 3 hits on 2 lines, and the tree holds 47 `first_of`/`facade_value` lines (facade
24, `viewport_tab.py` 20, `main_window.py` 3, two of them the definitions), so this was a 2 line change:

* landed at `atreeviewer/ui/facade.py:representation_space` (def `:1079`, tuple `:1089`):
  the tuple is `("space",)` alone, and a retired *value* is reported rather than translated
  (`facade.py:RETIRED_ROW_VALUES` `:696-698`), so a `part` row answers `""` with one note.
* the old `facade.py:2949` line (older tree) is `node_info` `:3433`, kept its shape: `_positive(first_of(row,`
  ("mesh_representation",), None))` under the new key (B08).  The synthesised `part` key is
  gone (B07) and its spelling now lives only in the refusal table, at `:678` and `:681`.

Out of scope for the same reason `("node", "id")`, `("leaf", "is_leaf")`,
`("name", "material")` and `("debug_layers_offered", "debug_layers")` are out of scope:
they name no retired word. Tolerating a degraded third-party controller is a robustness
question this contract does not decide; it only forbids tolerating the *old spelling*.
Leaving `("representation", "cluster")` behind would be the exact two-vocabulary failure
the decision forbids, which is the whole point of Q5.

### 2.D User-visible copy and document wording

| id | location | old | new |
| --- | --- | --- | --- |
| D01 | `core/model.py` module docstring | "what clusters a node owns, what space a cluster lives in"; "a part's mesh clusters and a leaf node's voxel levels are in part space" | "what representations a node owns, what space a representation lives in"; "a leaf's mesh representation and its voxel levels are in representation space" |
| D02 | `voxel_label` format | `"node %d voxel LOD %d (%.4f)"` | **byte for byte unchanged** (Q9). What changed is what the second number means and how it is produced: `model.py:voxel_label` (`:1304-1312`) formats the stored LOD index, and A42's shipped half landed with it (`lod_index` at `:1304`, `:1312`), the call site `model.py:721` walks the stored order without sorting, and the docstring "Coarse to fine rank and the voxel size" is now "The node's LOD index and the voxel size" with LOD 0 the finest (`:1306`, `:1308-1309`). dev7's `db03bd9` is the authority for the reversal; this contract only forbids re-wording the printed string |
| D03 | `mesh_label` format | `"node %d mesh (%d tris)"` | unchanged (Q9 covers both helpers). `tris` stays: it counts triangles, it does not name a record |
| D04 | controller fallback label | `"node %s %s cluster %s"` | `"node %s %s representation %s"` |
| D05 | facade fallback label | `"node {0} {1} cluster {2}"` | `"node {0} {1} representation {2}"` |
| D06 | outliner badge | `"vox {cluster}"`, `"mesh {cluster}"` at `hierarchy_outline.py:395/371` | landed (Q10) without the hash the proposal wrote: `"vox <index>"` / `"mesh <index>"` at `:418`/`:420`. The number is the representation index and `pick` takes one, so dropping it severs the badge-to-command path. `02_hierarchy_outliner.png` regenerates inside the ui commit |
| D07 | outliner tooltip | `"representation {0}  cluster {1}  {2} owned"` | `"representation {0}  index {1}  {2} owned"` -- the sentence otherwise reads "representation ... representation" |
| D08 | `model._fill_voxel_space` refusals | "cluster %d is claimed by both a leaf and an internal node", "node %d references voxel cluster %d, past the cluster count %d", "node %d voxel range [%d, %d) is outside the voxel cluster index array" | same shape, `cluster` -> `representation`, `voxel cluster` -> `voxel representation` |
| D09 | `model.HierarchyIndex.space_name` refusal | "cluster %d is not referenced by any node, so its space is unknown" | "representation %d is not referenced ..." |
| D10 | `resource.load` / `_check_*` refusals | "cluster index %d out of range 0..%d", "node %d references mesh cluster %d", "cluster %d references decode info %d" | "representation index %d out of range 0..%d", "node %d references mesh representation %d", "representation %d references decode info %d" |
| D11 | `resource.geometry` cache/decode refusals | "cluster %s counts %d bricks ...", "cluster %s material ranges [%d, %d) exceed ..." | `cluster` -> `representation` |
| D12 | renderer/controller notes | "geometry upload failed for cluster %d: ...", "cluster %d filter needs atreeviewer.render.channels" | "... for representation %d ...", "representation %d filter ..." |
| D13 | debug overlay notes | "cluster_bounds: %d draws have no usable box", "cluster_bounds: no resolved draw to bound", "selection_hull: none of %s matches a cluster or node", "selection_hull: no selection, hulling every cluster" | `representation_bounds:` / "... matches a representation or node" / "... hulling every representation" |
| D14 | `ui/viewport_tab.py` debug-layer menu | built from the controller's offered layer list, so B03 renames the entry text it receives. Its `facade_value(facade, ("debug_layers_offered", "debug_layers"))` tuple names no retired spelling and is **not** a C-note instance (see the scope line there) | `representation bounds` |
| D15 | shader comments | `common.wgsl:67` "// 0 = part, 1 = assembly", `:66` "// cluster lod error, voxel box size", `:75` `cluster: i32`, `:550`, `:640`; `voxel.wgsl` and `voxel_compute.wgsl` header comments (24 action hits across `render/shaders/` at the snapshot) | **all landed at `93b3663`**: `common.wgsl:76` reads `// lane 21: 0 = local, 1 = assembly`, `:75` is the `lod_error` lane ("voxel box size") and `:84` is `representation_index: i32` at lane 29, and the seven programs under `atreeviewer/render/shaders/` now hold 0 hits for `cluster` or any spelling of `part`. The English-verb sentence this row protected is gone by rewording rather than by a keep: what the snapshot printed at `:623` as "t > 1 clusters the normals" is `:632` "t > 1 pulls the normals together on the axis", so the shaders need no `keep:english` row |
| D16 | `docs/FORMAT.md` section 6 | was "Spaces: part versus assembly" at `c04c55f` | **already retitled at `1d55246`** to "Spaces: what a representation lives in" -- keep it (W5), and make sure the body states the two values as `local` / `assembly` once dev1 lands A09, with the single W3-marked builder sentence. The scanner reports 154 hits in the file at 4d19774, keeps 100 of them as builder names or byte authority (W2/W4/Q2), and leaves the other 54 -- 43 identifier-shaped, 11 prose -- as the wording pass dev8 owns |
| D17 | `docs/FORMAT.md` section 4 headings | `### PackedInstance (56 bytes)` | the headings carry the shipped sizes and the builder's struct names: `### PackedInstance (52 bytes)`, and 56 bytes for the representation record, one row per representation. That is the W2 intent already; under W8 it stays the builder's struct name as the heading subject, because section 4 is about the bytes. The viewer-facing sentence inside each section uses `representation` only |
| D18 | `docs/CONTRACT.md` | 229 hits in `tools/_rename.py`, 215 of them action (150 prose, 65 identifier-shape) on 203 lines; rulings 10.1 (key freeze), 10.6 (sibling key rule), 10.12, 10.67, 10.71 quote keys | viewer vocabulary per W6; the key lists follow B06/B17/B27/B28. A0 freezes the file: it changes by ruling number, so which of these 203 lines move is 6.11 item 2, not a sweep |
| D19 | `README.md` | 19 `cluster` lines, including literal JSON samples with `"clusters": 9`, `"cluster": 7`, `"cluster_summary"`, `"voxel_cluster": null`, and the 3.1 requirement row "mesh clusters and voxel clusters" | JSON samples follow B; requirement row 3.1 becomes "mesh representations and voxel representations" -- and `tests/test_static_rules.py::test_the_readme_matrix_mirrors_the_map_row_for_row` compares README against `REQUIREMENT_MAP` literally, so README and the map must move in one commit |
| D20 | `docs/ARCHITECTURE.md` | 15 `cluster` lines | W6 vocabulary pass |

--------------------------------------------------------------------------------
## 3. Public API after the retire

The three sections below are written to be copied into code. Signatures use the
python 3.10 comment-style annotations already in the tree. Every listed name is
public unless prefixed `_`.

### 3.1 `atreeviewer.core.resource.AtreeResource`

```
# structure
node_count() -> int
representation_count() -> int                     # was cluster_count
instance_count() -> int                           # unchanged

is_leaf(node: int) -> bool
node_children(node: int) -> List[int]
node_instance(node: int) -> Optional[int]
node_mesh_representation(node: int) -> Optional[int]
node_voxel_representations(node: int) -> List[int]
node_transform(node: int) -> np.ndarray           # representation -> assembly rows 0..2 lifted to 4x4

representations(node: int) -> List[RepresentationId]
default_representation(node: int) -> Optional[RepresentationId]

# one representation, addressed by its row
representation(index: int) -> np.void
is_voxel_representation(index: int) -> bool
representation_space(index: int) -> str           # SPACE_LOCAL or SPACE_ASSEMBLY
decode_info(index: int) -> np.void
material_ids_of_representation(index: int) -> np.ndarray
geometry(index: int) -> Geometry
clear_geometry_cache() -> None

# ownership (section 3.3)
representation_nodes(index: int) -> List[int]
representation_owner_node(index: int) -> Optional[int]
representation_owner_instance(index: int) -> Optional[int]

# summaries
summary() -> Dict[str, object]
node_summary(node: int) -> Dict[str, object]
representation_summary(rep: Union[RepresentationId, int]) -> Dict[str, object]
to_json(indent: Optional[int] = None) -> str
```

Removed with no replacement: `part_of_mesh_cluster`, `instance_of_cluster`,
`cluster`, `cluster_space`, `cluster_count`, `cluster_summary`, `is_voxel_cluster`,
`material_ids_of_cluster`, `node_mesh_cluster`, `node_voxel_clusters`,
`_part_ids`, `builder_version`, and the public attributes `clusters` and
`voxel_cluster_indices` (the row table becomes `representation_rows`, which is 9.3, and
the index stream becomes `voxel_representation_indices`).

`AtreeResource.representations` stays the *node* form and `representation(index)`
the *row* form. The pair reads unambiguously because one takes a node and one takes
an index, and it is the reason the short register in 1.4 exists. The ndarray itself is
`representation_rows`, not `representations`, for the third reason 9.3 records: the
payload already calls slot 4 `representations`, and a reader attribute that is a method
name on the same object is the ambiguity this contract is supposed to remove.

### 3.2 `atreeviewer.core.model`

```
SPACE_LOCAL: str = "local"                        # Q1, ruled. Was SPACE_PART = "part"
SPACE_ASSEMBLY: str = "assembly"                  # unchanged
KIND_MESH: str = "mesh"
KIND_VOXEL: str = "voxel"

RepresentationId(node: int, representation_index: int, kind: str, label: str,
                 lod_error: float = 0.0)
    .is_voxel -> bool

Geometry(representation_index: int, kind: str, space: str, lod_error: float,
         positions, indices, normals, tangents, colors, uv_sets,
         element_material, voxel_size, bounds, brick_counts, voxel_brick_index,
         brick_origin, brick_extent, voxel_ndf)
    .vertex_count -> int
    .brick_count -> int
    .is_voxel -> bool
    .to_info() -> Dict[str, object]

HierarchyIndex(nodes, representations, instances, voxel_representation_indices)
    .node_count, .representation_count, .leaf_mask
    .representation_is_voxel, .representation_space
    .representation_owner_node, .representation_owner_instance
    .space_name(representation_index: int) -> str
    .node_voxel_representations(node: int) -> List[int]
    .representations(node: int) -> List[RepresentationId]

HierarchyProjection(nodes, representations, voxel_representation_indices=None)
    ... node_at_row, row_of_node, depth, parent_row, child_indptr, child_rows,
        subtree_size, leaf, interior, root_rows, max_depth            # unchanged
    .rep_kind            (uint8 per row, REP_* -> REP_KIND_NAMES)     # unchanged
    .rep_index           (uint32 per row, K_INVALID_INDEX when absent)
    .reps_own, .reps_subtree, .triangles_own, .triangles_subtree,
      .voxels_own, .voxels_subtree, .elements_own, .elements_subtree  # per row
    .representation_triangles, .representation_voxels,
      .representation_bricks, .representation_elements,
      .representation_is_voxel                                        # per representation row
    .subtree_rollup(values), .subtree_rows(row), .children(row),
      .descendants(row), .ancestors(row), .rep_kind_name(row)
```

`HierarchyIndex.cluster_owner_nodes` is deliberately not carried over as an array of
the same shape -- see the Q3 cost measurement in 3.3.

### 3.3 The ownership queries that replace the `part_index` hole

The builder answered "which source mesh is this?" from `instances["part_index"]`. The
shipped instance record has no
such column, so the only honest answer is "which nodes reference this row of the
representation table", and everything else is derived from that. Three members, in
increasing cost:

```
def representation_nodes(self, index):
    # type: (int) -> List[int]
    """Every node that references this representation, ascending node id.

    A mesh representation and a leaf's voxel representations are shared by every
    leaf that draws that source surface, so this list normally has one entry per
    instance of it. An internal node's own voxel proxy is referenced once. Empty
    when the tree never reaches the row, which is a file the reader still loads
    but reports through representation_owner_node as None.

    Built once at load time as a CSR over node["mesh_representation_index"] and
    the node["voxel_index_offset", +count) spans of voxel_representation_indices.
    """

def representation_owner_node(self, index):
    # type: (int) -> Optional[int]
    """min(representation_nodes(index)), None when the row is unreferenced.

    This is what part_of_mesh_cluster's caller actually wanted: one stable node id
    for a representation shared by several leaves. Lowest, not first-seen, so the
    answer is stable across loads and across a reordered payload. The old method's
    docstring already promised the lowest numbered owning leaf; only the part half
    of the name was ever about the file.
    """

def representation_owner_instance(self, index):
    # type: (int) -> Optional[int]
    """The instance row of representation_owner_node(index), None when that node
    carries no instance.

    instance_of_cluster filled this for mesh representations only, because
    PackedInstance was reached through part_index. Here the owner is a node in all
    cases, so the answer is uniform: an internal node has no instance and returns
    None, which is the correct statement about a BVH proxy rather than a gap.
    Q4 records the behaviour change.
    """
```

**Q3 accepted, with the cost measured.** The concern was that `representation_nodes`
needs a CSR pass at load time on a path whose timing is pinned. Re-run against the
four shipped assets with this tree's container and model layers, best of 20, `py` 3.13:

| tier | nodes | representations | referencing pairs | CSR pass | read + array views |
| --- | --- | --- | --- | --- | --- |
| A | 2367 | 1231 | 8473 | 0.305 ms | 54 ms |
| B | 1579 | 837 | 5488 | 0.176 ms | 53 ms |
| C | 1240 | 639 | 4044 | 0.139 ms | 9 ms |
| D | 296 | 167 | 925 | 0.048 ms | 7 ms |

The pass is one `lexsort` over the `(row, node)` pairs plus a `bincount` and a `cumsum`
(`model.py:_build_owner_index` `:555-564`), and its input is the pair count: leaves plus every voxel index entry
the spans read -- 8473 on A, which is 1181 mesh pairs and the 7292 index entries. That is
0.57 per cent of asset A's load time and two orders of magnitude below the noise in the
selftest guard (contract 10.8 gives 50 s delivered, 120 s full). Memory is a uint32 row of
8473 entries plus an int64 `indptr` of 1232: about 44 KB on A. The asset scale is not going
to grow by 100x, so both members ship, and `representation_owner_node` is `indptr`-derived rather than a
separate cache: one structure answers both questions.

**Q4 accepted, recorded as a contract.** `instance_of_cluster` filled `owner_instance`
for mesh rows only, because the instance was reached through `part_index`; the new
definition answers from the owner node. This is a behaviour change, so it gets stated as
rules rather than as a comment, and `test_core_format.py` / `test_render_voxel.py` assert
the new ones:

* NA-1. `representation_owner_node(index)` is `min(representation_nodes(index))` -- the
  lowest referencing node id, `None` when nothing references the row. Stable across loads
  and across a reordered payload; never "first seen".
* NA-2. `representation_owner_instance(index)` is that node's instance, and `None` when
  the owner node carries none. An interior node's voxel proxy therefore has no owner
  instance, which is a true statement about a BVH proxy, not a gap.
* NA-3. A leaf's voxel representation now answers with that leaf's instance where the old
  method returned `None`. That asymmetry was an artifact of `part_index` and is retired
  with it.
* NA-4. Nothing publishes either answer. They are read by `representation_summary`, the
  outliner tooltip and the acceptance manifest; no notification carries them (10.77).
* NA-5. Ruling number: this needs a `docs/CONTRACT.md` entry when the key freeze of 10.2
  is next touched. The leader assigns the number; it is not 10.78 or higher by assumption.

Refusal rule (unchanged in substance, D08/D09): a representation claimed by both a
leaf and an internal node is still an `AtreeFormatError`, because its space would be
ambiguous. An out-of-range `mesh_representation_index` or voxel span is still refused
rather than filtered.

`summary()["parts"]` and `node_summary()["part"]` are deleted, not re-expressed. If a
caller needs "how many distinct source surfaces does this asset instance", it is
`summary()["mesh_representations"]`, which the existing mesh/voxel split already
computes. Adding a second count derived from `representation_nodes` is not proposed.

### 3.4 `atreeviewer.cli`

`protocol.py` is the single source of outward tokens: `DEBUG_LAYERS` gains
`representation_bounds` (B03); `COMMANDS` descriptions move per B24/B25; a new
module constant is **not** introduced for the representation-index spelling, because
`pick` already resolves a bare number through `_match_representation`.

`controller.py` public members after the pass:

```
representation_summary(index: int) -> Dict[str, Any]
chosen_representation(node: int) -> Optional[int]
available_channels(representation_index: Optional[int] = None) -> List[str]
describe(node: Optional[int] = None, ref: Any = None) -> Dict[str, Any]
node_row(node: int) -> Dict[str, Any]
representations(node: int) -> List[Dict[str, Any]]
```

`_fallback.py` (dev6) mirrors `AtreeResource` member for member with the same names,
because `test_static_rules.py::test_owner_member_names_in_the_cli_cannot_grow`
compares the fallback surface against the owner's.

### 3.5 `atreeviewer.render`

```
geometry.pack_draw_params(..., rep_index: int = -1, ...)   # lane 29
geometry.RenderItem(geo, node, representation_index, ...)
geometry.GpuGeometry(representation_index, ...)
geometry.transform_for(resource, node: int, representation_index: int)
channels.representation_is_voxel(resource, index: int) -> bool
channels.map_presence(resource, representation_index: Optional[int] = None)
channels.available_channels(resource, representation_index: Optional[int] = None)
channels.describe_channels(resource, representation_index: Optional[int] = None)
debug_overlay.REPRESENTATION_BOUNDS  # layer id, was "cluster_bounds"
```

**Q2 removed the round 1 carve-out.** The paragraph that used to live here kept the
record field spellings (`num_tris`, `lod_error`, `flags`, `decode_info_index`, ...) on the
argument that they are the builder's names and W2/W4 govern them. The user overruled that
in terms this ASCII-only file can only render as a translation: "apply the change in
full, strictly -- the on-disk names change too". So the rule now is:

* **Every viewer-side name that speaks a retired word changes, including the ones that
  name file sections and record fields**: `ARRAY_NAMES` slots 3 and 4 (A01/A02), the
  `array_dtypes()` keys and every `views["clusters"]` / `row["mesh_cluster_index"]`
  subscript that reads them (A07, A91b, A122/A124).
* **Names that carry no retired word are not collateral.** `num_tris`, `num_voxels`,
  `num_bricks`, `lod_error`, `position_offset`, `attribute_offset`, `attribute_stride`,
  `brick_offset`, `material_index` stay exactly as they are: they are not `part` or
  `cluster` wearing a builder hat, they are field names, and renaming them would be the
  unrequested architecture expansion this contract forbids. `flags` stays too, but only
  where it is the header's container-flag word: the representation row has no `flags`, it
  has `type` (A04), and the separate mesh and voxel attribute columns collapsed into the
  `attribute_offset` / `attribute_stride` pair above. If the leader wants the whole
  record vocabulary viewer-shaped, that is a second contract with its own table, not an
  implication of this one.
* **The bytes do not move.** A dtype field name is a *label on an offset*: numpy takes the
  position from the declaration order, and the reader slices by `ArraySpan.byte_offset`.
  Renaming `mesh_cluster_index` to `mesh_representation_index` changes no byte and no
  offset, which is why the size assertions keep their numbers (W8). `docs/FORMAT.md`
  section 3 and section 4 remain the authority for what each byte means, in the builder's
  words.
* **Both readers move together or the cross check lies.** `container.py` and `_fallback.py`
  hold independent offset tables and dtype declarations; the scanner reports the shared
  renamed names as `coupling [reader-oracle]`: `cluster_dtype`, `clusters`,
  `voxel_cluster_indices`, `mesh_cluster_index`. A parity test between two readers that
  both stopped reading the field is a green light about nothing.

The string class these live in is `rename-dtype-name` (105 hits), deliberately separate in
the report from `rename-json-key` (357) and `rename-archive-key` (17): the first is a label
on bytes, the second is the outward contract, the third is a document on disk.

--------------------------------------------------------------------------------
## 4. Per-file workload

Measured at `4d19774` by `py -X utf8 tools/_rename.py`, which prints the same totals
this section quotes, and whose `--selfcheck` case list pins the classification that
produces them. Round 1 wrote this section by grepping two words and reading the
result by eye; round 2 has a tokenizer, an allowlist and a disposition per hit, so
these are counted numbers. The baseline also moved (`c04c55f` -> `4d19774`) and the
method moved with it, so round 1's 2263 lines / 2916 tokens is not comparable to any
figure below and is not reused here.

**3443 hits need an action, on 2851 distinct lines in 49 files.** The gross totals --
4553 hits in 65 files, 1110 of them allowlisted -- are printed for completeness and they
drift by a few hits each time this document is edited, because the scanner counts
`docs/NAMING.md` and `tools/_rename.py` as `keep:naming-table` rows of its own table.
The action figures do not drift: no line in either file is actionable. Every number
below comes from the same run as the 3443.

Columns: **action** = hits needing a change; **lines** = distinct lines that change;
**ident** = `rename-identifier` + `rename-hidden-identifier` + `rename-dtype-name`;
**keys** = JSON keys + archive keys + space values; **del** = symbol deletions +
compat readers; **msg** = user-visible strings; **prose** = comments + docstrings +
documentation wording; **keep** = allowlisted hits.

| file | action | lines | ident | keys | del | msg | prose | keep |
| --- | --- | --- | --- | --- | --- | --- | --- | --- |
| `tests/test_core_format.py` | 628 | 457 | 482 | 65 | 18 | 32 | 31 | 5 |
| `tests/test_channels_synthetic.py` | 249 | 188 | 183 | 33 | 4 | 20 | 9 | 0 |
| `atreeviewer/cli/_fallback.py` | 233 | 196 | 139 | 10 | 1 | 22 | 61 | 19 |
| `docs/CONTRACT.md` | 215 | 203 | 65 | 0 | 0 | 0 | 150 | 14 |
| `atreeviewer/core/resource.py` | 208 | 156 | 144 | 9 | 5 | 17 | 33 | 1 |
| `atreeviewer/core/model.py` | 187 | 159 | 120 | 8 | 5 | 11 | 43 | 5 |
| `atreeviewer/cli/controller.py` | 172 | 131 | 95 | 35 | 1 | 8 | 33 | 5 |
| `tests/test_cli_end_to_end.py` | 165 | 127 | 75 | 61 | 1 | 19 | 9 | 5 |
| `tests/test_render_voxel.py` | 162 | 144 | 71 | 26 | 0 | 21 | 44 | 7 |
| `tests/fixtures/synth_atree.py` | 157 | 121 | 90 | 26 | 3 | 7 | 31 | 7 |
| `atreeviewer/ui/facade.py` | 145 | 116 | 79 | 37 | 3 | 1 | 25 | 2 |
| `tests/test_render_channels.py` | 116 | 116 | 78 | 2 | 0 | 8 | 28 | 1 |
| `atreeviewer/render/geometry.py` | 73 | 66 | 25 | 5 | 0 | 10 | 33 | 5 |
| `tests/test_material_columns.py` | 63 | 61 | 34 | 9 | 0 | 6 | 14 | 0 |
| `docs/FORMAT.md` | 54 | 39 | 43 | 0 | 0 | 0 | 11 | 100 |
| `atreeviewer/render/renderer.py` | 53 | 49 | 15 | 0 | 1 | 1 | 36 | 4 |
| `atreeviewer/ui/hierarchy_outline.py` | 47 | 39 | 28 | 8 | 0 | 1 | 10 | 12 |
| `tests/fixtures/synth_assets.py` | 47 | 34 | 18 | 8 | 16 | 0 | 5 | 1 |
| `atreeviewer/render/channels.py` | 44 | 39 | 27 | 2 | 0 | 0 | 15 | 2 |
| `atreeviewer/render/debug_overlay.py` | 42 | 41 | 8 | 6 | 0 | 2 | 26 | 0 |
| `tests/test_ui_app.py` | 41 | 39 | 22 | 9 | 0 | 3 | 7 | 7 |
| `tests/test_render_debug.py` | 38 | 38 | 10 | 11 | 0 | 4 | 13 | 1 |
| `tests/test_format_synthetic.py` | 36 | 29 | 20 | 13 | 0 | 2 | 1 | 0 |
| `atreeviewer/render/voxel_compute.py` | 32 | 31 | 8 | 2 | 0 | 5 | 17 | 3 |
| `atreeviewer/render/voxel.py` | 29 | 29 | 7 | 0 | 0 | 10 | 12 | 2 |
| `tests/test_ui_docks.py` | 29 | 29 | 9 | 13 | 0 | 2 | 5 | 6 |
| `tools/visual_acceptance.py` | 29 | 28 | 9 | 17 | 0 | 0 | 3 | 5 |
| `atreeviewer/render/_fake.py` | 28 | 27 | 14 | 7 | 0 | 0 | 7 | 2 |
| `README.md` | 23 | 22 | 8 | 0 | 0 | 0 | 15 | 4 |
| `atreeviewer/core/container.py` | 16 | 15 | 11 | 0 | 0 | 0 | 5 | 9 |
| `docs/ARCHITECTURE.md` | 16 | 16 | 2 | 0 | 0 | 0 | 14 | 2 |
| `atreeviewer/render/shaders/voxel_compute.wgsl` | 13 | 13 | 0 | 0 | 0 | 0 | 13 | 1 |
| `atreeviewer/render/shaders/voxel.wgsl` | 6 | 6 | 0 | 0 | 0 | 0 | 6 | 0 |
| `tests/test_cli_empty_session.py` | 6 | 6 | 0 | 1 | 0 | 2 | 3 | 0 |
| `atreeviewer/core/decode.py` | 5 | 5 | 0 | 0 | 0 | 0 | 5 | 1 |
| `atreeviewer/render/shaders/common.wgsl` | 5 | 5 | 1 | 0 | 0 | 0 | 4 | 1 |
| `tests/test_static_rules.py` | 5 | 5 | 0 | 4 | 0 | 0 | 1 | 15 |
| `atreeviewer/cli/protocol.py` | 4 | 4 | 1 | 1 | 0 | 2 | 0 | 6 |
| `tests/harness.py` | 4 | 4 | 4 | 0 | 0 | 0 | 0 | 4 |
| `tests/selftest.py` | 4 | 4 | 2 | 1 | 0 | 1 | 0 | 6 |
| `tests/test_cli_vram_pressure.py` | 4 | 4 | 0 | 0 | 0 | 1 | 3 | 2 |
| `atreeviewer/render/device.py` | 2 | 2 | 0 | 0 | 0 | 0 | 2 | 0 |
| `atreeviewer/ui/main_window.py` | 2 | 2 | 0 | 0 | 0 | 0 | 2 | 3 |
| `atreeviewer/_deps.py` | 1 | 1 | 1 | 0 | 0 | 0 | 0 | 0 |
| `atreeviewer/core/materials.py` | 1 | 1 | 1 | 0 | 0 | 0 | 0 | 3 |
| `atreeviewer/render/background.py` | 1 | 1 | 0 | 0 | 0 | 0 | 1 | 0 |
| `atreeviewer/ui/dock_manager.py` | 1 | 1 | 0 | 0 | 0 | 0 | 1 | 2 |
| `atreeviewer/ui/status_text.py` | 1 | 1 | 1 | 0 | 0 | 0 | 0 | 9 |
| `atreeviewer/ui/viewport_tab.py` | 1 | 1 | 0 | 0 | 0 | 0 | 1 | 5 |
| `docs/NAMING.md` | 0 | 0 | 0 | 0 | 0 | 0 | 0 | 461 |
| `tools/_rename.py` | 0 | 0 | 0 | 0 | 0 | 0 | 0 | 104 |
| `docs/v4_gaplist.md` | 0 | 0 | 0 | 0 | 0 | 0 | 0 | 141 |
| `docs/order_impact.md` | 0 | 0 | 0 | 0 | 0 | 0 | 0 | 33 |
| **total** | **3443** | **2851** | | | | | | **1110** |

Files not listed carry no hit of either word. The four 0-action rows are printed on
purpose: they are the files the next round must *not* edit. `docs/NAMING.md` and
`tools/_rename.py` are the table and the scanner (W7), and `docs/v4_gaplist.md` and
`docs/order_impact.md` are the wave 1 forensic record (section 7). The keep counts in
the `NAMING.md` and `_rename.py` rows are moving numbers -- they grow as this table grows
-- which is exactly why the gates exclude these files by name rather than by count, and
why they are not quoted as targets anywhere else in this document.

### The dispositions

| disposition | hits | share | section | what it costs |
| --- | --- | --- | --- | --- |
| `rename-identifier` | 1794 | 39.4 % | 2.A | mechanical once the new name is chosen |
| `rewrite-docstring` | 395 | 8.7 % | 2.D | reading, not searching |
| `rename-json-key` | 353 | 7.8 % | 2.B | every key needs its consumer found |
| `rename-archive-key` | 17 | 0.4 % | Q8 | one manifest key and its assertion |
| `rename-message` | 218 | 4.8 % | 2.D | the string and the test asserting it |
| `rewrite-comment` | 203 | 4.5 % | 2.D | reading |
| `rewrite-doc-prose` | 190 | 4.2 % | W1..W7 | reading |
| `rename-dtype-name` | 105 | 2.3 % | Q2 | the Q2 class; no byte moves |
| `rename-space-value` | 59 | 1.3 % | Q1 | value, constant, every branch |
| `delete-symbol` | 55 | 1.2 % | P1/P3 | the test using it goes too |
| `rename-hidden-identifier` | 51 | 1.1 % | hidden | highest risk per hit |
| `delete-compat-reader` | 3 | 0.1 % | Q5 | two-line deletions |
| `keep:naming-table` | 565 | 12.4 % | W7 | none, by definition |
| `keep:forensic-report` | 174 | 3.8 % | scope 7 | none |
| `keep:english` | 162 | 3.6 % | P4 | none, but it must be reviewed |
| `keep:upstream-name` | 132 | 2.9 % | W2/W4 | none |
| `keep:forensic-probe` | 60 | 1.3 % | scratch | none |
| `keep:byte-authority` | 17 | 0.4 % | Q2 | none |

Rolled up into the buckets a plan is written against: **identifier rename 1899
(41.8 %)**, **keys and values 429 (9.4 %)**, **hidden identifiers 51 (1.1 %)**,
**deletions 58 (1.3 %)**, **user-visible text 218 (4.8 %)**, **comments, docstrings and
prose 788 (17.3 %)**, **kept 1110 (24.4 %)**.

Two readings of that table change how the next round should be planned.

* **Identifier work is under half the job.** 788 hits are comments, docstrings and
  documentation prose, and 218 are user-visible strings: 29.3 % of the action set does
  not yield to search-and-replace, it yields to reading. A sweep that only renames will
  pass its own grep and fail this contract.
* **The high-risk class is the small one.** 51 `rename-hidden-identifier` hits name an
  identifier inside a string -- `getattr(projection, "rep_cluster")`,
  `if "mesh_cluster_index" in settable`, key-alias tuples. They are invisible to an AST
  rename and to a word-boundary sed, and each one degrades silently instead of raising.
  `py tools/_rename.py rename-hidden-identifier` lists all 51 with their lines, and
  `--selfcheck` pins the two shapes it looks for so a future edit cannot silently stop
  detecting them.

### Scope

* **product code (`atreeviewer/`, shaders included)**: 1352 action hits on 898 lines
  across 27 files. Concentration: `_fallback.py` 233, `resource.py` 208, `model.py` 187,
  `controller.py` 172, `facade.py` 145.
* **tests (`tests/`)**: 1754 action hits on 1177 lines across 17 files -- the largest
  block of the change and the only one with no runtime risk once it is green.
  `test_core_format.py` alone is 628.
* **docs**: 285 hits on 258 lines, plus `README.md` 23 on 22 lines. `docs/CONTRACT.md`
  215 of those are **frozen text** (A0): the contract changes by ruling number, not by a
  rename sweep, so this round's owner of the contract has to say which of those 203
  lines move (6.11 item 2). `README.md` 23 and `docs/ARCHITECTURE.md` 16 do change, and
  `tests/test_static_rules.py` mirrors README rows for row (D19).
* **tools**: 29 hits on 28 lines, and this is a trap rather than a workload. All 17
  `rename-archive-key` hits in the repository are `parts_lost_below` in
  `tools/visual_acceptance.py`, which is C06/C06b (Q8) and does change. The allowlist
  deliberately keeps the `tools/` probes as `keep:forensic-probe`: they quote the retired
  spellings on purpose, and renaming them destroys the evidence. The four files this row
  counted on the audited tree were
  `tools/_order_scan.py` (18), `tools/_v4survey.py` (26), `tools/_nvdata.py` (11) and
  `tools/_nvab.py` (3). Only `tools/_order_scan.py` is still in this tree; it now reads
  the format 5 header and carries the class on its own account, as do the surviving
  `tools/_mip_scan.py` and `tools/_scan.py`. The other three were deleted with the
  format 4 probes in `c1a2a01`, so those three counts are a record of the bake this table
  was measured on and have no live re-deriver here. Nothing in
  this worktree's `tools/` counts retired-word occurrences as an enforced baseline, and the
  warning round 1 raised about a static baseline counter has no target here: it does not exist
  in this tree, and would apply only if a merge brought `check_static_baselines.py` in.

### Coupling, which is what decides the commit split

`py tools/_rename.py --pairs` prints these groups. A coupling group is a set of files
sharing one retired spelling in a code class; **the whole group must move in one
commit, because the parity test between two readers compares names, and two
half-renamed readers agree with each other while both are wrong.**

* **[reader-oracle] -- 4 names, `atreeviewer/core/container.py` +
  `atreeviewer/cli/_fallback.py`**: `cluster_dtype`, `clusters`, `mesh_cluster_index`,
  `voxel_cluster_indices`. These are the array-name tables that the oracle and the
  container each hold their own copy of (A91b). This is the group the task asked to be
  flagged: renaming it in one file only makes the cross-validation green for the wrong
  reason.
* **[reader-oracle-fixture] -- 10 names, the two readers +
  `tests/fixtures/synth_atree.py`**: adds `cluster`, `cluster_flag_voxel`,
  `cluster_space`, `mesh_clusters`, `part`, `voxel_clusters`. The fixture writes the
  bytes both readers read, so it belongs to the same commit, not a later one.
* **[core-surface] -- 23 names, `resource.py` + `model.py` + `_fallback.py`**: the
  accessor surface (`cluster_count`, `is_voxel_cluster`, `material_ids_of_cluster`,
  `node_voxel_clusters`, `instance_of_cluster`, `space_part`, `mesh_owner_part`,
  `node_mesh_cluster`, `_check_cluster`, ...). Three files, one commit, or the model
  breaks on the first projection build.
* **[cli-ui-keys] -- 7 names, `controller.py` + `facade.py` +
  `tools/visual_acceptance.py`**: `chosen_cluster`, `cluster`, `cluster_space`,
  `clusters`, `mesh_cluster`, `part`, `voxel_clusters`. Outward keys and the assertions
  on them move together (B05, B06..B20).
* **[doc-mirror] -- 1 name, `README.md` + `tests/test_static_rules.py`**: `cluster`.
  Small, and the reason README and the static mirror belong to the same commit as the
  CLI tokens they document (D19).

Widest single names, one commit each wherever they appear, by files touched: `cluster`
33, `part` 27, `clusters` 20, `cluster_space` 14, `mesh_cluster_index` 13,
`voxel_clusters` 10, `mesh_cluster` 10, `cluster_summary` 10, `voxel_cluster_indices` 9,
`is_voxel_cluster` 9, `node_voxel_clusters` 8, `material_ids_of_cluster` 8,
`cluster_count` 8, `part_index` 7, `mesh_clusters` 7.

### Risks the totals hide

* **WGSL <-> CPU.** `DrawParams` is packed positionally into 32 lanes:
  `atreeviewer/render/geometry.py:823-892` writes `view[21]` from `space` and `view[29]`
  from `cluster`. Renaming the WGSL field and the `pack_draw_params` keyword is free;
  moving a lane is not. The 128-byte size and the 32-lane count are asserted elsewhere,
  so the rename is name-only and the assertions keep their numbers. The scanner confirms
  round 1's correction: all 24 shader action hits are `rewrite-comment`, because no
  shader statement dereferences `.cluster` today.
* **String-named members.** The 51 hidden-identifier hits are the whole reason an AST
  rename is not enough: `getattr(projection, "rep_cluster")`,
  `if "mesh_cluster_index" in settable`, and the key-alias tuples name an identifier
  inside a string. `tests/test_static_rules.py` is in the same class: it reads constant
  names out of source text, so its string literals move in the commit that renames the
  constants they name.
* **Test budget.** `tests/selftest.py` enforces a 50 s wall clock on the delivered tier
  and 120 s on the full tier (contract 10.8). The rename adds no runtime work, but
  `tests/fixtures/synth_atree.py` carries 157 action hits and is the file most likely to
  change fixture build time. Re-measure the delivered tier after the fixture commit, not
  after the last commit.
* **`check_ascii`.** `tests/test_static_checks.py::test_everything_is_ascii` covers `.md`
  files, so this document and every documentation pass must stay ASCII. It is the reason
  the Q2 ruling is quoted as a translation in 3.5 rather than in its original wording.
* **The baseline could not load an asset.** `atreeviewer/core/model.py` once indexed the
  instance row with `instances["part_index"]`, a field the shipped instance record does not
  have, so `AssetModel` raised
  `ValueError` inside the loader, and that round's `core/resource.py:760` in the older tree read a field the
  shipped header does not define. Both are dealt with: no product site reads either name, and
  the two mentions left are prose that explains the removal (`resource.py:802-805`). So
  the serial rename is validated by loading an asset, not only by the format and oracle
  tests -- the 2026-12-13 re-read loaded all four shipped files through `core/resource.py`
  and through `cli/_fallback.py` and got section 2's counts on both paths. Rule 6 put them
  first, and the chain that closed them is recorded in 9.1.

--------------------------------------------------------------------------------
## 5. Mechanical rules for the rename

These exist because the failure mode of a 3000-line rename is a silent partial pass.
Every count below is `py -X utf8 tools/_rename.py` at `4d19774`. Section 9 carries the
same recipes as re-measured on the round 3 delivery, including the two exclusions the
delivery had to add and why each one is allowed.

1. **Longest first, and never bare words.** Rewrite compound identifiers before any
   prefix is shortened: `part_of_mesh_cluster`, `instance_of_cluster`,
   `mesh_cluster_index`, `voxel_cluster_indices`, `material_ids_of_cluster`,
   `is_voxel_cluster`, `cluster_summary`, `cluster_space`, `cluster_count`,
   `CLUSTER_FLAG_VOXEL`, `CLUSTER_DTYPE`, `SPACE_PART` -> `SPACE_LOCAL` (Q1: the name
   changes *and* the value changes to `"local"`, in the same edit -- changing one and
   not the other is how a silent default survives), `clusters_own`, `rep_cluster`,
   `cluster_bounds` -- only then a bare `cluster` token pass.
2. **Never sed `part`.** The retired word is a substring of ordinary English all over
   this tree: measured at this baseline, 128 `apart`, 10 `partition`, 8 `partial`,
   4 `partially`, 3 `counterpart`, 2 `rpartition`, plus the command splitter's local
   `parts` and the `test_static_rules.py` `test_id.split(".")` idiom. The scanner
   allows 162 hits through `keep:english` in 43 files; a word-boundary rewrite kills
   the rest silently, and NAMING section 1.3 already names every P1/P2 site by file and
   identifier, which is the list to work from.
3. **Never sed `cluster` either, as a substring.** Two English uses of the noun-as-verb
   must survive: `atreeviewer/render/shaders/common.wgsl:623` ("t > 1 clusters the
   normals on the axis") and `tests/test_ui_app.py:2672` ("clustering at one edge of
   the load"). Note the second one is invisible to the scanner -- `clustering` is not a
   domain term, so it is never emitted as a hit at all, keep or otherwise. That is the
   difference between this tool and a grep, and the reason rule 4 exists.
4. **Quoted names get their own pass, and the scanner has a class for them.** 51
   `rename-hidden-identifier` hits name an identifier inside a string: the
   `getattr`/`hasattr`/`setattr` family and membership tests such as
   `if "mesh_cluster_index" in settable`. `py tools/_rename.py
   rename-hidden-identifier` prints them with their lines. Then
   `grep -rn '"cluster\|"part\|_cluster\|_part'` must return only P4 prose.
5. **Acceptance gates.** A run is complete when all four hold, in this order.

   G1 -- product and test code carry no cluster noun, except where they quote a builder
   symbol or speak English:

   ```
   grep -rniIE 'cluster' atreeviewer tests tools --exclude='_rename.py' \
     | grep -vE 'common\.wgsl:623|test_ui_app\.py:2672' \
     | grep -viE 'PackedCluster|PackedVoxelCluster|AssemblyTree|clusterOrder'
   ```

   answers 138 lines on `d34650c`, 98 of them the executor and the five section 7 probes
   that the form below drops on purpose, 21 in the `cli/protocol.py` refusal table, 10 in
   the facade's; one exclusion is dead, `common.wgsl` has no cluster line at any path.

   As run on the delivery (`66e79e3`) but without the excludes `c1a2a01` made dead (the note
   under the recipe names them), and this is the form the next round should use:

   ```
   grep -rniIE 'cluster' atreeviewer tests tools \
     --exclude='_rename.py' --exclude='_apply_naming.py' \
     --exclude='_order_scan.py' --exclude='_mip_scan.py' \
     | grep -vE 'common\.wgsl:623|test_ui_app\.py:2672' \
     | grep -viE 'Packed[A-Za-z]*|AssemblyTree|clusterOrder|clusterIndex|meshCluster' \
     | grep -viE '`[^`]*cluster[^`]*`'
   ```

   returned nothing on the tree it was run on. Four additions, each one a class rather than
   a wish (9.7 counts them):
   the executor and the `tools/` probes are the section 7 forensics, which report the
   retired spellings as their subject and are refused by the tool itself; `Packed[A-Za-z]*`,
   `clusterIndex` and `meshCluster` are builder struct and column names the byte tables
   quote; the last filter is the W3 convention, a retired spelling inside backticks is a
   quotation and not a use. Measured stage by stage on the delivered tree: 133 lines with
   only the round 2 `--exclude='_rename.py'`, 76 with the executor out too, 14 with the
   section 7 probes out, 0 after the two added classes. The 62 probe lines counted there are
   why the recipe names files rather than raising a count threshold. That run excluded
   `_v4survey.py`, `_nvdata.py` and `_nvab.py` by name as well; the three were deleted with
   the format 4 probes in `c1a2a01`, so their flags are gone from the form above and the
   stage counts quoted here belong to the tree they were taken on.

   G2 -- no retired part identifier survives as a name:

   ```
   grep -rnIE '(^|[^A-Za-z0-9_])(part_index|add_part|mesh_owner_part|owner_part|_part_ids|part_of_mesh_cluster|instance_of_cluster|SPACE_PART)([^A-Za-z0-9_]|$)' \
     atreeviewer tests tools --exclude='_rename.py'
   ```

   prints 31 lines today, all quotations or the executor; the form below is the real gate.

   As run on the delivery it needed one filter, and the reason is Q2 rather than convenience;
   the form below is that recipe with the three probe excludes `c1a2a01` made dead removed:

   ```
   grep -rnIE '(^|[^A-Za-z0-9_])(part_index|add_part|mesh_owner_part|owner_part|_part_ids|part_of_mesh_cluster|instance_of_cluster|SPACE_PART)([^A-Za-z0-9_]|$)' \
     atreeviewer tests tools \
     --exclude='_rename.py' --exclude='_apply_naming.py' \
     --exclude='_order_scan.py' --exclude='_mip_scan.py' \
     | grep -viE '`[^`]*part'
   ```

   returned nothing on the tree it was written on: 21 lines there, 20 on `d34650c`, because the
   filter is single-backtick and the tree now quotes the column as `` ``part_index`` ``.  All 20
   spell the stored column as the builder names it, the byte authority the round 3 brief protects
   ("the C++ record and the format tables keep their spelling").  `SPACE_PART` needs no allowance:
   seam F deleted the constant, and the surviving `model.py:26` mention is a comment that says the
   builder calls the space that, which is not the constant name.  The delivery run also excluded
   `_v4survey.py`, `_nvdata.py` and `_nvab.py`; those probes were deleted in `c1a2a01` and their
   flags are gone above, which changes nothing -- the form printed here still returns nothing on
   the format 5 tree.

   G3 -- docs carry the retired word only in an allowed form. Its first reading subtracted
   the builder's own spellings from every `Cluster` under the shipped documents and expected
   silence from what was left, so

   ```
   grep -rniIE 'cluster' README.md docs/ARCHITECTURE.md docs/FORMAT.md docs/CONTRACT.md \
     | grep -viE 'PackedCluster|AssemblyTreeDefinitions|as the builder names it'
   ```

   answered 46 lines on the tree it was written on and 41 on `d34650c`, never none, and the W5
   acknowledgement it points at is not in `docs/FORMAT.md`; the survivor is `model.py:26`.

   That form predates the retirement inventory and cannot be satisfied by it: a section
   whose whole subject is "these are the spellings that went away" has to write them. The
   delivered gate therefore separates quotation from use by the backticks, not by count:

   ```
   grep -rniIE '[A-Za-z_]*[Cc]luster[A-Za-z_]*' README.md docs/ARCHITECTURE.md \
     docs/FORMAT.md docs/CONTRACT.md | grep -viE '`[^`]*cluster[^`]*`'
   ```

   returns 6 lines on the 2026-12-13 re-read (51 with the backticked ones included), and they
   are listed one by one in 9.7: two unbackticked builder-struct rows, one element-size
   row, the quoted requirement-matrix sentence, the README builder attribution, and one line
   of the marked ruling region that quotes the stale name. The retired header dump line left
   the list when `docs/CONTRACT.md` section 2 was rewritten against the shipped headers. The
   filter is case-insensitive on purpose: an uppercase builder constant inside backticks is
   still a quotation, and a case-sensitive filter would report `CLUSTER_DTYPE` as residue.

   The same question for the part identifiers:

   ```
   grep -rniIE '(^|[^A-Za-z0-9_])(part_index|part_of_mesh[a-z_]*|node_part|NODE_PART_KEY|SPACE_PART|mesh_owner_part|owner_part|_part_ids)([^A-Za-z0-9_]|$)' \
     README.md docs/ARCHITECTURE.md docs/FORMAT.md docs/CONTRACT.md \
     | grep -viE '`[^`]*part'
   ```

   returns nothing, so no unquoted retired identifier is left in the documentation, and
   `part space` is likewise absent from those four files; the only survivor is `model.py:26`.

   G4 -- the scanner agrees, which is the gate that did not exist in round 1:

   ```
   py -X utf8 tools/_rename.py --gate
   ```

   exits 0 only when every remaining hit is in a `keep:` class. It self-excludes
   `docs/NAMING.md` and itself from the action counts (W7), so it can be run at any
   point in the sequence without the contract table showing up as work.

   Baselines, measured on `4d19774` before any rename, so the gates are known to detect
   something: **G1 2406 lines, G2 47 lines, G3 257 lines, G4 3443 action hits in 49
   files.** Round 1 quoted 2263 / 55 / 264 on `c04c55f`; the differences are the merge
   of the byte-layout work, not a measurement change. On the round 3 delivery the same four
   recipes read **G1 0 (76 with the probes included), G2 0 (21), G3 8 unquoted of 56, G4
   2039 hits with 0 actions in 60 files** -- 9.6 has the run and the `d34650c` re-read.

   G5 -- a quotation that carries a retired spelling on purpose is marked, so that the
   next reader is told rather than left to guess, and so the scanner can prove the
   remaining count is deliberate:

   ```
   py -X utf8 tools/_rename.py --all --category keep:annotated | grep ':keep:annotated'
   grep -rn 'naming:keep' README.md docs tests atreeviewer tools --include='*.py' \
     --include='*.md' | grep -v '_rename.py'
   ```

   The first prints the annotated hits with their reason, the second the markers that
   created them; the two lists have to agree apart from the marker sentences of this file.
   The scanner grew two annotation forms in round 3, because a decision log and a
   retirement inventory both have to write the dead spellings to say anything, and no
   grep pattern can tell such a paragraph from an unfinished rename: a line ending in
   `# naming:keep` (or the `<!-- naming:keep ... -->` form in markdown) is
   `keep:annotated`, and `naming:keep-begin` / `naming:keep-end` mark a region. The class
   is stated as locations, not as a count, because mentioning the marker in this file adds
   to it exactly as W7 says of the table class. On the delivery it is seven places: three
   test names that assert a retired spelling is *absent*, which renaming would silently
   delete (`tests/test_render_channels.py:2711`, `tests/test_render_voxel.py:2422`,
   `tests/test_ui_app.py:1611`), and two doc regions -- `docs/CONTRACT.md` 6762..6925, the
   rulings 10.85-10.87 decision log, 45 hits, and `docs/FORMAT.md` 1283..1336, Appendix B's
   retirement inventory, 29 hits. A new region has to name its reason on the begin line,
   and the marker line counts as annotated too, so an unmarked block cannot hide inside a
   marked one.

   Then `py tests/selftest.py` passes inside the delivered tier's guard, and
   `py -X utf8 tools/check_ascii.py` stays green throughout.

6. **Seven commits, in this order, one behaviour each.** This is the split for the next
   round, derived from the coupling groups in section 4 rather than from the layer
   order, because a layer-boundary split puts `container.py` and `_fallback.py` in
   different commits and that is the one arrangement that produces a falsely green
   cross-validation.

   | # | commit | contents | why it must be this one |
   | --- | --- | --- | --- |
   | 1 | `fix(load): read v4 without the retired field` | **landed and removed**: no product site reads `instances["part_index"]` or `builder_version`, so the sites have no line to point at; the prose that explains both is `resource.py:802-805` | no gate can be run against a real asset while these raise, and they are the only sites whose *removal* is required before a rename of anything else |
   | 2 | `refactor(core): retire the container array names` | `container.py` + `_fallback.py` + `tests/fixtures/synth_atree.py`, every name in the [reader-oracle] and [reader-oracle-fixture] groups | coupling: 4 and 10 names shared across exactly these three files; the oracle and the fixture write and read the same bytes |
   | 3 | `refactor(core): rename the representation surface` | `resource.py` + `model.py` + `_fallback.py`, the 23 [core-surface] names, the `delete-symbol` ownership APIs of section 3.3, and `tests/fixtures/synth_assets.py` (47 hits, 16 of them deletions of the fixture part vocabulary) | the coupling group is those three files or the model breaks on the first projection build; `__slots__` are strings, so a missed one is an `AttributeError` at build time, not an import error |
   | 4 | `refactor(cli): tokens, keys and the fallback oracle text` | `protocol.py`, `controller.py`, remaining `_fallback.py` messages, the [cli-ui-keys] keys | B01..B20 are outward contract; the pick token is unchanged (Q6), so only the prose and keys move |
   | 5 | `refactor(ui): summary keys, badges and status copy` | `facade.py`, `hierarchy_outline.py` (47 hits), the rest of `atreeviewer/ui/` (`status_text.py`, `viewport_tab.py`, `main_window.py`, `dock_manager.py`, `theme.py`), plus the [doc-mirror] README rows | D06 badge text is byte-identical (Q9/Q10); pixel baselines are regenerated in this commit, not silently |
   | 6 | `refactor(render): packer keyword and shader comments` | `geometry.py`, `renderer.py`, `channels.py`, `debug_overlay.py`, `voxel*.py`, the three `.wgsl` files | 24 shader hits are comments only; the ABI lanes stay put, so this commit must not change a byte of `pack_draw_params` order |
   | 7 | `test+docs: assertions, manifest keys, prose and the gates` | all remaining `tests/`, `tools/visual_acceptance.py` (the 17 `parts_lost_below` archive keys, Q8), `README.md`, `docs/ARCHITECTURE.md`, `docs/FORMAT.md` W1..W7, `docs/CONTRACT.md` only where ruled | last, because the tests are the measurement of commits 1-6; docs after code so the wording describes the code that exists. The forensic reports and the `tools/_` probes stay untouched (section 7) |

   If commit 7's test churn hides a regression, split it: 7a assertions, 7b prose. Do
   not merge two commits to save a push.
7. **Do not add aliases.** No `cluster = property(representations)`, no
   `part_of_mesh_cluster = representation_owner_node`, no dual key reader. Q5 rules the
   same way for compat readers: they are deleted, not extended. The rule "old format is
   retired, no compatibility" extends to names.

--------------------------------------------------------------------------------
## 6. Q1..Q10 rulings, and where each one lands

Round 1 asked ten questions. All ten are ruled. This section is the record: the
ruling in the leader's words as relayed, the place in this document that carries it,
and what it commits the next round to. Nothing below is still open unless it is in
6.11.

| # | ruling | lands at | consequence, measured |
| --- | --- | --- | --- |
| Q1 | The first space value is **`local`**; `assembly` is unchanged. The change came with a loud rejection of any other value in the same round. | 1.3 (P2, P2-reject), 2.A A09/A114/A115, 3.1, 3.2, 5 rule 1 | landed at `93b3663`: the silent default is gone -- `DRAW_SPACE_LANES` (`geometry.py:91-93`) holds two rows, `normalize_draw_space` (`:842-858`) raises `GeometryUploadError` on any other token, `draw_space_lane` (`:861-865`) is the only road to lane 21, and `GeometryCache.upload` defaults the row at `:1352-1353` to `DRAW_SPACE_LOCAL`.  The `rename-space-value` class reports 0 residue here (`--lexicon` prints no `space-value` subkind); the two sites that still spell the retired token are refusal-table entries, classed `keep:refusal-table` by `--all`: `facade.py:682` and `fixtures/synth_atree.py:164` |
| Q2 | **Full change, on-disk field names included** -- the online names move too. The document must state that the bytes stay positional and that FORMAT.md keeps the builder's names as the authority. Mappings: `clusters` -> `representations`, `voxel_cluster_indices` -> `voxel_representation_indices`, `mesh_cluster_index` -> `mesh_representation_index`. | 1.5 W8, 2.A A01/A02/A06/A07, 2.B B05, 2.C intro, 3.5 | 105 `rename-dtype-name` hits. No offset and no `ARRAY_ELEMENT_SIZES` number moves; those assertions keep their values and lose the retired words. Both readers move in the same commit (4. Coupling, A91b) |
| Q3 | Accept the CSR cost, with a measurement paragraph on asset scale and build time. | 3.3, at "Q3 accepted, with the cost measured" | Table of tier / nodes / representations / pairs / CSR time / read time; the CSR pass is 0.57 % of asset A's read time, so the cost argument closes rather than being outvoted |
| Q4 | Accept the owner-instance semantic change, written as a new contract rather than a rename. | 3.3 (NA-1..NA-5) | 5 assertions. `representation_owner_nodes` is indptr-derived, so both the list and the scalar ship. Ruling number in CONTRACT.md is still to be assigned (6.11) |
| Q5 | Delete the multi-key compat readers. No compatibility. | 2.C rule C-note | Exactly 3 hits, both sites in `atreeviewer/ui/facade.py` (:826, :2949). 41 multi-key call sites exist in the tree; only these name a retired spelling, so the deletion is enumerable and small |
| Q6 | Keep the `pick` token as written; change the prose. | 2.B B02 | No grammar change, so `test_static_rules.py`'s README mirror stays row-for-row except for the keys in 2.B |
| Q7 | The `describe` top-level key is **`representations`**. | 2.B B16 | README's literal samples change (D19). The 10.6 sibling-key reading that round 1 recorded is kept as the reason; a one-line escape hatch is written next to it in case the leader later prefers the singular |
| Q8 | `parts_lost_below` -> **`rows_lost_below`**, and no archive version field is added. | 2.C C06 (the key) and C06b (no version field) | 17 `rename-archive-key` hits, all in `tools/visual_acceptance.py`. Old manifests are simply re-generated; nothing reads them back |
| Q9 | Label strings stay **byte-for-byte unchanged**; their meaning becomes the LOD index with LOD0 = finest. | 2.D D02/D03, 2.A A42 (`rank` -> `lod_index`, landed at `model.py:voxel_label` `:1318`) | Zero pixel churn from labels. The call site is `atreeviewer/core/model.py:721`. The ordering claim itself stays dev7's (section 7) |
| Q10 | The badge keeps **its index**: `hierarchy_outline.py:_compose_text` `:418` writes `"vox 7"`, no hash, and `pick` takes one. | 2.D D06, D19 | `02_hierarchy_outliner.png` regenerates inside commit 5 of rule 6 and the commit message calls that out |

### 6.11 Still open, and who owns each

These are not naming questions. They are the inputs this document cannot produce by
itself, and each one blocks a specific commit.

1. **CONTRACT.md ruling number for NA-1..NA-5** (Q4). 2.A A0 says the contract changes
   by ruling, not by sweep. The five assertions in 3.3 need numbers before commit 3 can
   reference them. Owner: leader.
2. **Which CONTRACT.md lines move** -- closed on the merged tree, not by this file. The
   round 3 sweep took all 215 action hits on 203 lines it counted there, and G4 now
   files none against a document; what is open at 10.79 is dev4's half, not a name.
3. **The `describe` key reading behind B16.** `representations` is ruled. The
   recorded reading is "the key names the section that lists representation rows".
   If the leader meant "plural because it holds a list", B16's escape hatch is one line
   and costs nothing. Owner: leader, at most a sentence.
4. **Whether the forensic reports are ever renamed.** `docs/v4_gaplist.md` (104 hits at
   `93b3663`) and `docs/order_impact.md` (8) are allowlisted as `keep:forensic-report`:
   record the retired layout, and rewriting them destroys the evidence. If the team
   wants them renamed for consistency, that is a scope change, not a rename, and it
   should be a separate commit after the gates pass. Owner: leader with dev5/dev7.
5. **`docs/FORMAT.md` Appendix C's questions** belong to dev8 and the leader, not here.
   This document answers Appendix B (section 8) and stops.

--------------------------------------------------------------------------------
## 7. Explicitly out of scope

* Header size 240 -> 168, `format_version` 3 -> 4, `ARRAY_ELEMENT_SIZES` index 1
  56 -> 52, `PackedInstance` losing `part_index`, and the removal of
  `builder_version`, `max_cluster_bricks` and the tail pad: dev3
  (`atreeviewer/core/container.py`) and dev4 (`tests/fixtures/synth_atree.py`). Landed
  on `4d19774`; this contract does not reopen it, and rule 6 commit 1 only removes the
  two consumers that still read the retired field.
* Voxel span ordering coarse-to-fine versus fine-to-coarse, and the LOD0-is-finest
  claim D02/D03 now encode: dev7 (`docs/order_impact.md`). Q9 fixes the *string*, not
  the ordering.
* Whether the shipped asset scan recurses into a subdirectory of
  `assets/yoshino_cherry_01`: the user ruled "top level only"; `resource.find_assets`
  already globs one level and the four shipped assets sit at that level, so this is a
  behaviour question, not a naming one.
* The format-version gate itself (`SUPPORTED_FORMAT_VERSIONS`, and the refusal text an
  unsupported file produces): the container layer, with the fallback reader keeping its own
  copy. Q5 says the *compat readers*
  go; it does not say the *compat diagnostic* goes.
* `docs/CONTRACT.md`'s frozen text, except through ruling numbers (A0, 6.11 item 2).
* The `tools/` ad-hoc probes this round left alone. `tools/_v4survey.py` and
  `tools/_order_scan.py` read a retired layout on purpose, so renaming them destroyed wave 1
  evidence; `tools/_nvdata.py` and `tools/_nvab.py` called the pre-rename row API and broke on
  the renamed row keys (`audit R3`). Of those four only `_order_scan.py` is still in the tree,
  ported to the format 5 header and still out of scope here; the other three were deleted with
  the format 4 probes in `c1a2a01`, so there is no file left to rename. Probe names are file
  names, so they are not naming residue either.
* Anything that moves a byte: no offset, no element size, no `DrawParams` lane index,
  no header field order. 1.5 W8 and 3.5 bound the change to names.

--------------------------------------------------------------------------------
## 8. Answers to FORMAT.md Appendix B

`docs/FORMAT.md` lists six alignment TODOs addressed to this document and asks that
nothing there pre-empt these rulings. Here is the answer to each, in its numbering.

1. **`cluster_space`, `cluster_summary`, `representation_dict` and its `cluster` key.**
   `cluster_space` -> `representation_space`, and its value becomes `"local"` (Q1).
   `cluster_summary` -> `representation_summary` (A30). `representation_dict` keeps its
   name and its `cluster` member becomes `representation_index` inside the row and
   `representations` as the section key (B16, B17/B18).
2. **The accessor family.** `instance_of_cluster` -> `representation_owner_instance`
   with the Q4 semantics (3.3); `part_of_mesh_cluster` -> `representation_owner_node`;
   `node_mesh_cluster` -> `node_mesh_representation`; `node_voxel_clusters` ->
   `node_voxel_representations`; `cluster_count` -> `representation_count`;
   `material_ids_of_cluster` -> `material_ids_of_representation`; `_check_cluster` ->
   `_check_representation`; `is_voxel_cluster` -> `representation_is_voxel`; the
   `geometry(cluster)` entry point takes `representation`. Full rows in 2.A.
3. **Summary keys and `kind` values.** `part` -> `local`, `mesh_cluster` ->
   `mesh_representation`, `voxel_clusters` -> `voxel_representations`, `cluster` ->
   `representation_index`; `owner_node`, `owner_instance`, `space` and `kind` name no
   retired word and are collateral-free -- they do not change. The `kind` *values*
   `mesh` and `voxel` stay byte-identical (they are `KIND_MESH` / `KIND_VOXEL` and the
   pick token), which is the Q6 ruling in the same breath.
4. **`RepresentationId.rank` / `.level` and the label text.**  There is no `rank` member
   to rename: the delivered dataclass is `(node, representation_index, kind, label,
   lod_error)` at `model.py:RepresentationId` `:176-180`.  `lod_index` is a *published row key*
   (`facade.py:fill_lod_indices` `:942`, read by `lod_index_of` `:913`), and A42's shipped half landed with it.
5. **`CLUSTER_DTYPE`, `CLUSTER_FLAG_VOXEL`, `ARRAY_NAMES`, `KIND_*`, `parent_lod_error`.**
   All of them change (Q2, "full change, online names too"): `REPRESENTATION_DTYPE`,
   `representations`, `voxel_representation_indices`. The flag constant disappears rather
   than being renamed, because the row now has a `type` field (A04).
   `KIND_MESH` / `KIND_VOXEL` name no retired word and stay. `parent_lod_error` already
   uses the viewer's word and stays too; the builder's `parentMinError` stays in
   FORMAT.md as the authority (W8), which is the answer to the last clause.
6. **The stored-record convention.** FORMAT.md is right to keep the builder's struct names
   (`PackedRepresentation`, `PackedInstance`) as the builder's words, and that stays; the
   builder's "part" is not a column the shipped instance record carries, so it is a history
   word rather than a heading word. The
   viewer-facing name for the row a representation points at is **the representation row**
   (or, when the packaging matters, **the packaged row**); 1.1 forbids `part row`,
   `cluster row` and any new noun for it. So Appendix B6 has exactly one paragraph to
   change: the one that says a viewer sentence about the stored row should read as the
   builder's record, and that sentence is now `the representation row`.

--------------------------------------------------------------------------------

## 9. Round 3 execution record

Delivered on `dev/2-rename`, branched from main at `94a32a1`, pushed nowhere, and merged
into main by `33abbc1`, so what follows is merged fact rather than a delivery claim. The
section is the record of the run section 5 planned: what landed in which commit, where
the delivery and the plan differ, what the gates measure, and which residue is on
purpose. Numbers taken before the merge stay labelled; 9.6 and 9.7 carry the re-count.

### 9.1 The chain as it landed

| rule 6 | hash | subject | measured on that commit's own diff |
| --- | --- | --- | --- |
| 1 | `320f8ca` / `94a32a1`, already on main | `fix(load)`: the two reads of the retired field | nothing left to remove; the chain started at commit 2 |
| -- | `edd8c84` | `chore(tools)`: the executor, plus round 3 scope in the gate | new file, 30 selfcheck cases, no product file touched |
| 2 + 3 | `a5f0951` | `refactor(core)`: the representation surface and the reader words | 449 hits in six files, 397 applied from the tables, 29 kept |
| 2 | `4f04dce` | `refactor(fixtures)`: the writer vocabulary, `NAME_SPELLING` deleted | 260 hits (169 + 91), 239 mechanical, 20 by hand, 2 kept; 8 of 8 emitted assets sha256-equal to HEAD |
| 4 | `9de9729` | `refactor(cli)`: disclosure wording and the space-value copy | 8 hits, 5 gone, 3 kept |
| 5 | `70636a6` | `refactor(ui)`: outline vocabulary, `NODE_PART_KEY` deleted (seam E) | 254 hits, 214 gone, 40 kept |
| 6 | `cea2ec8` | `refactor(render)`: the debug layer (seam B), the packer keyword, shader prose | 350 hits, 333 gone, 17 kept; 32 `pack_draw_params` lanes unmoved |
| 7 | `a27be5a` | `refactor(product)`: the last prose hits and the locals spelled `parts` | `atreeviewer/` 120 hits / 5 actionable -> 97 / 0 |
| 7 | `66e79e3` | `test(v4)`: assertions, test names, manifest keys | `tests/` 1308 / 1139 -> 127 / 0, 16 files, 1214 insertions 1239 deletions |
| 7 | (this commit) | `docs+tools`: prose, README transcripts, the scanner and the acceptance tool | `docs/` 1753 / 102 -> 0 actionable, `tools/` 317 / 12 -> 0, README 30 / 7 -> 9 / 0 |

Gross hit counts for a directory drift by a few hits whenever this file is edited, because
the scanner counts its own rows (W7). The actionable column does not drift, which is the
column the acceptance asks about.

### 9.2 Where the delivery departs from the plan, and why

1. **Rule 6 commit 1 was already on main.** Nothing in round 3 could be described as
   "removal before rename", so the first delivery commit is the surface rename.
2. **Commits 2 and 3 merged into `a5f0951`.** `ARRAY_NAMES` slot 4, the instance and node
   dtype labels, and the `HierarchyIndex.__slots__` strings are one rename seen from three
   files; split, the intermediate commit cannot build a projection, which is worse than the
   risk the merge created. The anti-pattern rule 6 names -- `container.py` and
   `_fallback.py` in different commits -- did not happen: both are in `a5f0951`.
3. **The fixture landed after the reader** (`4f04dce` after `a5f0951`), which is the reverse
   of the planned order. Consequence stated plainly: an intermediate checkout of `a5f0951`
   is not a green test tree. Round 3 never claimed otherwise; rule 6's own argument is that
   commit 7 carries the measurement, so each earlier commit was verified by the checks that
   can run inside it (gate, `compileall`, `check_ascii`, import sweep, and for `4f04dce` the
   sha256 identity of every emitted asset). Full-suite evidence exists for the delivery head
   only.
4. **Commit 7 became three commits** -- product prose, tests, then docs and tools -- rather
   than the two (7a, 7b) rule 6 allowed. The product half turned out to hold the last five
   actionable hits of `atreeviewer/`; folding them into a 1139-hit test commit would have
   left a commit whose message could not state what it changed.
5. **`delete-symbol` sites were renamed, not deleted.** The gate filed six grouping locals
   as "derived instead" (`renderer.py` 1325/1340/1341, `status_text.py` 282,
   `check_py310.py` 96/99, `visual_acceptance.py` 659). Deleting them means restructuring
   the loop that builds the value, which is a behaviour change, and round 3's brief forbids
   one. They are now `key_items`, `fields`, `names` and `needle`. The deletions the plan did
   require happened as deletions: `NODE_PART_KEY` and its ten-line rationale, the
   `NAME_SPELLING` switch, the `mesh`/`part` chance in `_representation_kind`, and the
   `space`/`cluster_space` alias pair in `representation_space`.

### 9.3 The row table is `representation_rows`, not `representations`

A43 and A14 both planned `.representations` for the ndarray of stored rows. That is three
meanings on one attribute name: `representations(node)` is the per-node id list, which
`AtreeResource` already had, `representations` is the payload label of slot 4, and the
attribute would be a table. The delivered names are

```
AtreeResource.representation_rows        resource.py:117  = views["representations"]
HierarchyIndex.representation_rows       model.py:386, in __slots__ at :368
AtreeResource.representations(node)      resource.py:313  the node form, unchanged
AtreeResource.representation(index)      the row form, unchanged
```

The payload label and the attribute are deliberately different spellings for different
things: the tuple in `container.py` is the file's name for the array, the attribute is the
reader's name for the table built from it. A43, A14 and section 3.1 now say this.

### 9.4 How the two registers actually landed

Section 1.4 makes the canonical register mandatory for public methods, parameters, dtype
fields, JSON keys, CLI tokens and WGSL fields, and allows the short register for
function-locals and projection columns only.  Re-read at `93b3663`: that is what shipped.

| row | proposed | shipped | why |
| --- | --- | --- | --- |
| A95 | `pack_draw_params(..., rep_index=-1)` | `representation_index: int = -1`, `geometry.py:878` | a public keyword argument is canonical by 1.4; one vocabulary across controller -> facade -> packer -> shader |
| A113 | `rep_index: i32` in `common.wgsl` | `representation_index: i32,  // lane 29`, `common.wgsl:84` | a struct field is canonical by 1.4; the lane number and order are untouched |
| A104 | `_representation_kind(row, rep_index)` | `_representation_kind(row, representation_index)`, `facade.py:_representation_kind` (`:3891`) | same rule; the call site `_chosen_entry` `:3479` passes the canonical name |
| A119 | `world_positions(rep_index)` | `world_positions(representation_index)`, `fixtures/synth_atree.py:world_positions` `:2312` | a method parameter is canonical by 1.4 |
| A105 / B28 | bundle keys `rep_index`, `reps_own` | as proposed, `facade.py:HIERARCHY_BUNDLE_KEYS` `:1257-1282` | these are projection columns, which 1.4 puts in the short register, and the row is also where `rep_kind` lives |
| D15 | shader comments and the `common.wgsl` field list | as proposed | comment text only; no lane, binding or buffer size moved |

`representation_rows` (9.3) is a name the pass did not produce: the executor maps
`clusters` to `representations` (`_apply_naming.py:143`, `:155`, `:167`) and `a5f0951`
edited the pair by hand.  Audit 6 is the other miss, and it is dev1's code: `finest_voxel` and
`coarsest_voxel` take the short `rep_ids` (`model.py:finest_voxel:115`, `model.py:coarsest_voxel:146`),
where 1.4 wants the register, and `model.py:finest_voxel` `:138` cites a rep_ids that is not there.

### 9.5 Scanner and executor changes made during the run

Each line is a classification rule the delivery added or corrected, and the `--selfcheck`
case that pins it (42 cases now, from the 28 round 2 ended with).

1. Docstrings win over the code-shape patterns: `` `indexed by node or cluster id` `` in a
   docstring is wording, not a member read by name. Fixed in `edd8c84`; the dtype tables are
   the single exception.
2. `docs/review/**` is another member's tree, so a hit there is recorded as
   `keep:review-record` and never rewritten (791 hits at `93b3663`, the largest class).
3. Coupling groups are matched by glob, not by suffix, so `tests/fixtures/**` and the
   `.wgsl` files appear in the report instead of being silently skipped.
4. A name bound from `.split()` / `.strip()` / `join()` is `keep:english`, not a symbol:
   `for part in member.split(".")` is an idiom (P4), pinned at selfcheck case
   `atreeviewer/_deps.py`.
5. A retired spelling in a string that is a *key* is `rename-json-key` or
   `rename-archive-key`; a retired spelling in a sentence is prose. The key branch needed a
   shape guard, because "the `clusters` array" is a byte name and `"there are no clusters"`
   is wording.
6. A backticked builder name is `keep:byte-authority` anywhere, including a comment
   (`atreeviewer/core/container.py` case) and a markdown heading, and a sentence that says
   *the builder calls it X* is `keep:upstream-name` -- which is the class that carries the
   one allowed W5 mention (`model.py:SPACE_LOCAL` `:26`, pinned by `tools/_rename.py:2937-2939`).
7. `naming:keep` on a line, or `naming:keep-begin` / `-end` around a block, is
   `keep:annotated`: a retirement inventory and a decision log have to write the dead
   spellings. G5 is the gate that reads them.
8. `tools/_apply_naming.py` is `keep:executor-map`: its whole body is a list of old
   spellings mapped to new ones, and the executor asks `classify` for every site so the two
   can never disagree about a class.
9. A path-looking span (`cache/probe_cluster.py`) is a forensic filename, not a name to
   rename; a use-before-store site is reported rather than renamed, because inventing a
   binding is how a rename produces an `AttributeError` three layers away.
10. G5-style prose guard: "the part 10.55 withdraws" is a ruling citation, and both
    spellings on one line are intentional in the refusal tables, which `tools/_rename.py:REFUSAL_TARGET`
    (`:306`) exempts by name -- `atreeviewer/cli/protocol.py:RETIRED_WIRE_KEYS` (`:200`) is one of them.

### 9.6 The gates re-measured on the delivery

```
G1 0 lines           (133 with only round 2's exclude, 76 with the executor out, 14 in scope)
G2 0 lines           (21 before the quotation filter, all 21 naming the stored column)
G3 6 lines           (50 including backticked quotations), 0 unquoted part identifiers
G4 exit 0, 0 actionable hits, in 60 files   (`93b3663`: 119; this delivery: 140, none in a doc)
G5 12 marked locations at `93b3663`: six regions (34 hits in CONTRACT, 29 in FORMAT, 65 here,
   35 in `docs/review/**`) and six inline marks (3 tests, 3 here); here 129 marks, 0 in review.
```

G4's gross hit total is the one number in this section that is not stable: 2039 before this
section was written, 2166 on the 2026-12-13 re-run, 2489 at `93b3663`, 2740 in 65 files at
`d34650c`, 2734 on this tree, because deleting a stale annotation deletes a hit.  The
140 actionable are 135 in `synth_assets.py`, 3 in `synth_atree.py`, 2 in `facade.py`, none of them in a doc.

and the two checks the delivery report as its own:

```
py -X utf8 tools/check_ascii.py        98 files clean at delivery, 105 at `93b3663`, 112 here
py -X utf8 tests/selftest.py --quick --refresh --budget 900     delivery: 1128 pass, 10 fail,
   4 error, 13 skip in 45.93s;  this tree: 1143 pass, 0 fail, 0 error, 13 skip in 42.13s of the
   900s budget, 1165 cases over the 1123 baseline, no coverage-0.00000 left.  Main: 1132 / 10 / 0 / 13.
```

The coverage class of failure disappeared the way section 4 predicted it would: the
`--refresh` manifest no longer pairs a renamed case with a stale module name, so the
instrumented runs are counted rather than skipped.

### 9.7 Residue allowlist

Scanner hits per root, re-counted at `93b3663` on 2026-12-13 by `tools/_rename.py`'s own
classifier, with no scratch file in the scan.  The `docs` column holds this file's 518 out:

| class | README | product | tests | tools | docs | review | reason |
| --- | --- | --- | --- | --- | --- | --- | --- |
| `keep:upstream-name` | 2 | 51 | 32 | 0 | 140 | 0 | builder struct, column and record names the format contract quotes, plus the W5 space comment at `model.py:26` |
| `keep:english` | 4 | 44 | 132 | 3 | 26 | 0 | P4: ordinary English ("part of the picture", "clustering at one edge") |
| `keep:forensic-report` | 0 | 0 | 0 | 0 | 112 | 0 | `docs/v4_gaplist.md` (104) and `docs/order_impact.md` (8), section 7 |
| `keep:byte-authority` | 0 | 16 | 10 | 0 | 24 | 0 | Q2: the bytes and the offsets do not change, so the lines that state them keep the stored spelling |
| `keep:annotated` | 0 | 0 | 3 | 0 | 63 | 35 | the `naming:keep` markers, G5: 34 in CONTRACT, 29 in FORMAT, 65 here, 35 in `docs/review/**`, three test names |
| `keep:naming-table` | 3 | 11 | 9 | 159 | 2 | 0 | rows whose subject is a retired spelling; the 11 in `cli/protocol.py` and `ui/facade.py` are the refusal tables, unexplained by any ALLOWLIST row |
| `keep:forensic-probe` | 0 | 0 | 0 | 76 | 1 | 0 | the `tools/_` survey scripts, section 7 |
| `keep:executor-map` | 0 | 0 | 0 | 103 | 0 | 0 | `tools/_apply_naming.py`, whose body is old-spelling to new-spelling pairs |
| `keep:review-record` | 0 | 0 | 0 | 0 | 0 | 791 | `docs/review/**`, another member's tree, recorded and never rewritten (`93b3663`) |
| **total** | **9** | **159** | **268** | **341** | **368** | **826** | 2489 hits over 64 files at `93b3663`; 119 actionable and 46 keeps with no row, none of the actions in a document |

The documentation lines G3 leaves, each with the rule that allows it. The byte-layout
rewrite moves the `docs/FORMAT.md` ones, so they are named by their place in that document
rather than by a line number:

| line | content | allowed by |
| --- | --- | --- |
| `docs/FORMAT.md` section 4, representation heading | the builder's struct name as the heading subject, one row per representation | Q2, W2, struct name in a heading |
| `docs/FORMAT.md` array table, representation row | the same struct name with the element size it stores | Q2, same |
| `docs/FORMAT.md` element-size row | the element the representation array stores | Q2, the element the array stores |
| `docs/FORMAT.md`, quoted requirement-matrix sentence | inside the marked Appendix B region | G5 |
| (was `README.md:5`) | the builder attribution clause -- gone: this tree's opener names representations only | -- |
| (was `docs/CONTRACT.md:89`) | the retired header dump line | gone with section 2's 2026-12-13 rewrite |
| `docs/CONTRACT.md`, marked ruling region | quotes the stale name as the stale name | inside the ruling region, G5 |

The 119 actionable hits at `93b3663` are all code: 78 plus 4 in `tests/fixtures/`, 21 in
`cli/protocol.py`, 12 in `ui/facade.py`, 4 in `ui/dock_manager.py`.  No document is one.

### 9.8 Handover

* **Wire truth for dev5 and dev6.** `load` answers `format_version`, `nodes`,
  `representations`, `mesh_representations`, `voxel_representations`, `instances`,
  `leaf_nodes`, `materials`; `describe` answers `target`, `representation`,
  `published_representation`, `node_summary`, `representation_summary`; `pick` answers
  `representation_index`, `kind`, `label`, `lod_error`, `node`, `selected`, `space`. The old
  `clusters`, `cluster`, `cluster_summary`, `voxel_cluster` and `part` keys are gone: an
  attribute sweep of `AtreeResource` and `FallbackResource` over the synthetic asset finds
  no stale name on either object, `container.ARRAY_NAMES == _fallback.ARRAY_NAMES` is the
  cross-validation the plan asked for, and no alias was left behind (rule 7).
* **Assertions that now need real numbers, not names.** The eight this delivery listed
  are superseded by `docs/review/w3_rename_audit.md` 6, which classifies the residue it
  could run (1128 / 10 / 4 / 13) into seven classes; class D's five stale pins are the
  only numeric ones, and none of the seven is a document.  This worktree carries no
  `assets/`, so dev8 states the gate residue it can measure (9.6, 9.7) and not the run.
* **`docs/CONTRACT.md` section 2 once stated container 2, a retired format version, a 240 byte
  header and 56 byte instances** while rows 3 and 4 of the same table carried the retired
  array names. That was closed on 2026-12-13 against the headers of that day: section 2 read
  them back and named the four files it measured. The shipped headers now read container 2
  and format version 5 over the eleven-array table with a 168 byte header, so section 2 is due
  the same re-read -- it is not this contract's file to edit (A0).
* **The recorded default-tier manifest** still names cases by their pre-rename functions, so
  cases that only run in the default tier are attributed to old names until someone re-runs
  that tier with `--refresh`.
* Not done, by instruction rather than by omission: no push, no merge, no commit on main.
