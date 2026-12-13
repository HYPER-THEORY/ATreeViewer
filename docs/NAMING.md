# NAMING.md -- the `representation` terminology contract

Status: proposal for leader adjudication. Nothing in this file is applied to product
code yet; it is the single table every implementation member follows once it is
approved.

Scope: retire the viewer terms `part` and `cluster` completely and replace them with
`representation`, with no backward compatibility. This covers code identifiers, CLI
command and argument tokens, JSON keys, the keys already written to disk by the
window layout and the acceptance manifest, user-visible copy, and the wording of
`README.md` and `docs/`.

Evidence base: measured on `dev/2` at `c04c55f` with the interpreter `py`.
Counts are in section 4.

--------------------------------------------------------------------------------
## 1. Terminology boundary

### 1.1 What a representation is

A **representation** is one geometric form that a node can be displayed as. It is
exactly one row of the file's representation table (the array the builder declares
as `PackedCluster`), and it is one of two kinds:

* a **mesh representation** -- the exact source surface, `lod_error == 0.0`,
  carrying triangles, indexed by `node.mesh_representation_index`;
* a **voxel representation** -- one LOD level, `lod_error == voxel size`,
  carrying bricks and voxels, reached through the node's
  `[voxel_index_offset, voxel_index_offset + voxel_index_count)` span of
  `voxel_representation_indices`.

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
| `instance` | yes | v4 still stores `PackedInstance` (52 bytes: 3x4 transform + max_scale); a leaf node names one |
| `brick` | yes | a 4x4x4 group of voxels *inside* one voxel representation; independent of packaging |
| `material`, `material_range`, `decode_info` | yes | unchanged roles; a material range is a run of elements of one representation |
| `element` | yes | the draw unit of a representation: one triangle for a mesh, one brick for a voxel |
| `subtree`, `mip`, `lod_error`, `bounds`, `lod_sphere` | yes | structural, unrelated to packaging |

The one rule that survives verbatim in meaning and changes only in words:
a leaf node's representations are in their own space and must be pushed through the
node's instance transform; an internal node's voxel representations are assembly
space proxies and must be drawn with an identity transform.

### 1.3 What `part` meant, and what replaces each meaning

`part` was the builder's identity for one source mesh that many instances share. v4
removes `PackedInstance::part_index`, so the file no longer names parts at all. The
surviving viewer uses of the word decompose into four distinct things, and each gets
its own name rather than one overloaded replacement:

| old meaning | example today | new name |
| --- | --- | --- |
| (P1) the source-mesh identity of a mesh representation | `part_of_mesh_cluster(c)`, `instances["part_index"]`, `node_summary["part"]`, `summary["parts"]`, `HierarchyIndex.mesh_owner_part` | **deleted.** Reconstructed as the set of nodes that reference the representation: `representation_nodes(index)` and `representation_owner_node(index)` (section 3.3) |
| (P2) the coordinate space a representation's own vertices live in | `SPACE_PART = "part"`, `cluster_space(...) -> "part"`, `pack_draw_params(space="part")` | `SPACE_REPRESENTATION = "representation"` (see Q1) |
| (P3) the fixture-side grouping of one mesh plus its voxel levels | `AtreeBuilder.add_part(mesh, voxels)`, `builder.parts`, `add_instance(part_index, transform)` | **deleted.** The grouping already exists as `node.mesh_representation_index` plus the node's voxel span, which is what `add_node` writes |
| (P4) the bare English word ("the part of the file that ...", "apart", "partial", "partition", "parts of a split string") | most of `status_text.py`, `theme.py`, `dock_manager.py`, `_deps.py`, `protocol.py` | **unchanged.** Not a hit; never renamed mechanically |

(P4) is the reason section 5 forbids a blind `s/part/representation/`. Measured:
349 lines contain the standalone word `part` or `parts`, and only 80 token
occurrences across the whole tree are (P1)/(P2)/(P3).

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
source still says `PackedCluster`, `partIndex`, "part space". The viewer must not
acquire a second vocabulary, so the builder names are quarantined.

* **W1 -- viewer vocabulary is the subject.** Every sentence about what the viewer
  stores, returns, draws or refuses uses `representation`. A builder-native name is
  never the subject of a claim about viewer behaviour.
* **W2 -- one parenthetical per structure.** Each structure section of FORMAT.md
  section 4 opens with the viewer name and one quoted source symbol, in exactly this
  form:

  `### Representation record (64 bytes; builder source name: `PackedCluster`)`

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
* **W5 -- the retired space word appears once.** FORMAT.md section 6 is retitled
  "Spaces: representation versus assembly", and its first line carries the whole
  debt to the builder: `the builder calls the first space "part space"`. No other
  occurrence of that phrase survives in the viewer tree.
* **W6 -- `docs/CONTRACT.md` and `docs/ARCHITECTURE.md` are viewer documents.** They
  get no W2/W3 allowance: they use `representation` everywhere, and cite the builder
  only through a pointer to FORMAT.md.
* **W7 -- this table is the only place that lists both spellings.** Members must not
  add a second glossary to their own document, and `NAMING.md` is not duplicated into
  FORMAT.md.

--------------------------------------------------------------------------------
## 2. Mapping tables

Row count: 188 entries (A: 126, B: 34, C: 8, D: 20). "old -> new"; DELETE means the
name disappears with no replacement in the same table.

### 2.A Identifiers (types, functions, methods, fields, variables, constants)

core/container.py (dev3 owns this file; listed because the names are shared):

| id | old | new |
| --- | --- | --- |
| A01 | `ARRAY_NAMES[4] == "clusters"` | `"representations"` |
| A02 | `ARRAY_NAMES[3] == "voxel_cluster_indices"` | `"voxel_representation_indices"` |
| A03 | `CLUSTER_DTYPE` | `REPRESENTATION_DTYPE` |
| A04 | `CLUSTER_FLAG_VOXEL` | `REPRESENTATION_FLAG_VOXEL` |
| A05 | `__all__` entries for A03/A04 | the new names, kept sorted |
| A06 | `HEADER_DTYPE` field `max_cluster_bricks` | DELETE with the v4 header; no viewer name is needed (dev3) |
| A07 | `array_dtypes()` dict keys | follow A01/A02 |
| A08 | `ARRAY_ELEMENT_SIZES` comment "one cluster" | "one representation" (values unchanged) |

core/model.py:

| id | old | new |
| --- | --- | --- |
| A09 | `SPACE_PART = "part"` | `SPACE_REPRESENTATION = "representation"` (Q1) |
| A10 | `SPACE_ASSEMBLY = "assembly"` | unchanged |
| A11 | `RepresentationId.cluster` (field) | `RepresentationId.representation_index` |
| A12 | `Geometry.cluster` (field) | `Geometry.representation_index` |
| A13 | `Geometry.space` values | follow A09; field name unchanged |
| A14 | `HierarchyIndex.clusters` | `HierarchyIndex.representations` |
| A15 | `HierarchyIndex.cluster_count` | `HierarchyIndex.representation_count` |
| A16 | `HierarchyIndex.voxel_cluster_indices` | `voxel_representation_indices` |
| A17 | `HierarchyIndex.cluster_is_voxel` | `representation_is_voxel` |
| A18 | `HierarchyIndex.cluster_space` | `representation_space` |
| A19 | `HierarchyIndex.cluster_owner_nodes` | `representation_owner_node` (scalar int64, -1 when unreferenced; Q3) |
| A20 | `HierarchyIndex.mesh_owner_instance` | `representation_owner_instance` (Q4) |
| A21 | `HierarchyIndex.mesh_owner_part` | DELETE (no v4 source) |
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
| A42 | `voxel_label` / `mesh_label` | names unchanged; formats in D02/D03 |

core/resource.py:

| id | old | new |
| --- | --- | --- |
| A43 | `AtreeResource.clusters` | `.representations` |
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
| A70 | `from .model import SPACE_PART` | `SPACE_REPRESENTATION` |
| A71 | `AtreeResource.builder_version` property | DELETE (v4 header; dev3) |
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

render layer:

| id | old | new |
| --- | --- | --- |
| A92 | `RenderItem.cluster` | `RenderItem.representation_index` |
| A93 | `_Draw.cluster` (renderer) | `_Draw.representation_index` |
| A94 | `FakeGeometry.cluster` | `FakeGeometry.representation_index` |
| A95 | `pack_draw_params(..., cluster=-1)` | `(..., rep_index=-1)`; still lane 29 (section 4 WGSL note) |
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
| A114 | `tests/fixtures/synth_atree.py::AtreeBuilder.add_mesh_cluster(spec, space="part")` | `add_mesh_representation(spec, space="representation")` |
| A115 | `add_voxel_cluster(spec, space="part")` | `add_voxel_representation(spec, space="representation")` |
| A116 | `add_part(mesh_cluster, voxel_clusters)` | DELETE (P3) |
| A117 | `AtreeBuilder.parts` list and `self.parts` reads | DELETE (P3) |
| A118 | `add_instance(part_index, transform)` | `add_instance(transform)` -- one positional less |
| A119 | `world_positions(cluster)` | `world_positions(rep_index)` |
| A120 | `synth_atree.CLUSTER_DTYPE`, `CLUSTER_FLAG_VOXEL` | A03/A04 forms |
| A121 | `synth_atree.INSTANCE_DTYPE` field `part_index` | DELETE (v4, 52-byte instance) |
| A122 | `synth_atree.NODE_DTYPE` field `mesh_cluster_index` | `mesh_representation_index` |
| A123 | `synth_atree.ARRAY_NAMES`, `ELEMENT_SIZES` | follow A01/A02 |
| A124 | `synth_atree.read_back`/`verify_written` array keys | follow A01/A02 |
| A125 | `synth_assets.py` locals `part_branch`, `part_leaf`, `branch_levels`, `cube_mesh` | `source_branch`, `source_leaf`, rest unchanged (P3 fixture names) |
| A126 | test helpers `cluster_has_brick`, `cluster_at`, `projection_cluster_table`, `EMPTY_BUILDER_CLUSTERS`, `REAL_VOXEL_CLUSTER` | `representation_has_brick`, `representation_at`, `projection_representation_table`, `EMPTY_BUILDER_REPRESENTATIONS`, `REAL_VOXEL_REPRESENTATION` |

### 2.B Outward contract: CLI tokens and JSON keys

| id | surface | old | new |
| --- | --- | --- | --- |
| B01 | CLI command names | none named after the retired terms (`describe`, `nodes`, `node`, `representations`, `pick`, `select`, `channel`, `debug`, ...) | **unchanged** -- see the note below |
| B02 | `pick` bare-number argument | documented as "a cluster id" | documented as `representation-index`; grammar token stays `<index-or-label>` and still accepts a representation index last (Q6) |
| B03 | `debug <layer>` token | `cluster_bounds` | `representation_bounds` |
| B04 | `voxel_granularity` tokens | `voxel`, `voxel_brick` | unchanged |
| B05 | `info` reply, `counts`/`arrays` keys | `clusters`, `voxel_cluster_indices` | `representations`, `voxel_representation_indices` |
| B06 | `representations[]` row, `describe` nested rows, `pick` reply, notification payload | `cluster` | `representation_index` |
| B07 | `node_summary` key | `part` | DELETE |
| B08 | `node_summary` key | `mesh_cluster` | `mesh_representation` |
| B09 | `node_summary` key | `voxel_clusters` | `voxel_representations` |
| B10 | `node_summary` key | `voxel_levels` | unchanged (count of voxel representations; already free of the retired word) |
| B11 | `node_summary` key | `representations`, `representation_labels`, `default_representation` | unchanged |
| B12 | `node_summary` key | `space` | unchanged; its value set changes with A09 |
| B13 | `summary()` keys | `clusters`, `voxel_clusters`, `mesh_clusters` | `representations`, `voxel_representations`, `mesh_representations` |
| B14 | `summary()` key | `parts` | DELETE |
| B15 | `summary()` key | `builder_version` | DELETE (v4 header, dev3) |
| B16 | `describe` reply keys | `cluster`, `cluster_summary`, `published_cluster` | `representation`, `representation_summary`, `published_representation` (Q7) |
| B17 | `representation_summary()` keys | `cluster`, `owner_node`, `owner_instance`, `space`, `kind`, `label`, `elements`, `bricks`, `voxels`, `material_runs`, ... | `representation`, `owner_node`, `owner_instance`, rest unchanged |
| B18 | `Geometry.to_info()` keys | `cluster`, `space`, `elements`, `bricks` | `representation`, rest unchanged |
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

Measured result: **no key written to disk by the product carries either retired
word.** The retire therefore needs no migration, and the honest statement is that
one, not a long table.

| id | artifact | audit result | action |
| --- | --- | --- | --- |
| C01 | `dock/state` (QSettings) | opaque `saveState()` blob; it serialises objectNames, and every objectName is `tab_<id>`, `hierarchyOutline`, `viewportHost`, `materialProps*`, `mainStatus`, ... -- none carries `cluster` or a P1 `part` | no migration; no `LAYOUT_VERSION` bump *for this change* |
| C02 | `dock/layout_mode` | `tabs`, `split_h`, `split_v`, `grid` | unchanged |
| C03 | `dock/order`, `dock/visible` | `hierarchy`, `viewport`, `material` | unchanged |
| C04 | `dock/version` | `LAYOUT_VERSION = 5` | unchanged by the rename. If dev1..dev8 change what the archived geometry means, the bump is a separate decision, not a naming one |
| C05 | material preset files (`PRESET_FORMAT_KEY`, `PRESET_FORMAT_VERSION = 2`) | no retired key | unchanged |
| C06 | `visual_acceptance.json` manifest | carries `"cluster"` per representation row, `"chosen_cluster"`, `"rep_count"`, and `"parts_lost_below"` | rename to `representation_index`, `chosen_representation`, `rep_count`, and `parts_lost_below` -> `rows_lost_below` (its `parts` means outline rows, so it is P4 wearing a domain-looking name -- see Q8) |
| C07 | `tools/pixel_baseline/*.png`, `tests/cache/debug_font_atlas.png` | filenames free of the retired words | unchanged |
| C08 | picked representation, selection, draw set | held in memory only (`Selection`, `_chosen`), never archived | unchanged |

Rule C-note (applies to A107 and to every `first_of`/`getattr` chain that reads two
key spellings): a reader that accepts a second spelling is a compatibility shim. The
user ruled "no backward compatibility", so these fallback tuples are **collapsed to
the single new key**, not renamed pair-wise. Concretely
`first_of(item, ("space", "cluster_space"), "")` becomes `str(item.get("space", "") or "")`,
and `_positive(first_of(row, ("mesh_cluster", "part"), None))` becomes
`_positive(row.get("mesh_representation"))`. Leaving `("representation", "cluster")`
behind is the exact two-vocabulary failure the decision forbids.

### 2.D User-visible copy and document wording

| id | location | old | new |
| --- | --- | --- | --- |
| D01 | `core/model.py` module docstring | "what clusters a node owns, what space a cluster lives in"; "a part's mesh clusters and a leaf node's voxel levels are in part space" | "what representations a node owns, what space a representation lives in"; "a leaf's mesh representation and its voxel levels are in representation space" |
| D02 | `voxel_label` format | `"node %d voxel LOD %d (%.4f)"` | unchanged string (no retired word); the `rank` argument keeps its coarse-to-fine meaning only until dev7's order ruling lands (Q9) |
| D03 | `mesh_label` format | `"node %d mesh (%d tris)"` | unchanged |
| D04 | controller fallback label | `"node %s %s cluster %s"` | `"node %s %s representation %s"` |
| D05 | facade fallback label | `"node {0} {1} cluster {2}"` | `"node {0} {1} representation {2}"` |
| D06 | outliner badge | `"vox {cluster}"`, `"mesh {cluster}"` | `"vox #{rep_index}"`, `"mesh #{rep_index}"` (Q10) |
| D07 | outliner tooltip | `"representation {0}  cluster {1}  {2} owned"` | `"representation {0}  index {1}  {2} owned"` -- the sentence otherwise reads "representation ... representation" |
| D08 | `model._fill_voxel_space` refusals | "cluster %d is claimed by both a leaf and an internal node", "node %d references voxel cluster %d, past the cluster count %d", "node %d voxel range [%d, %d) is outside the voxel cluster index array" | same shape, `cluster` -> `representation`, `voxel cluster` -> `voxel representation` |
| D09 | `model.HierarchyIndex.space_name` refusal | "cluster %d is not referenced by any node, so its space is unknown" | "representation %d is not referenced ..." |
| D10 | `resource.load` / `_check_*` refusals | "cluster index %d out of range 0..%d", "node %d references mesh cluster %d", "cluster %d references decode info %d" | "representation index %d out of range 0..%d", "node %d references mesh representation %d", "representation %d references decode info %d" |
| D11 | `resource.geometry` cache/decode refusals | "cluster %s counts %d bricks ...", "cluster %s material ranges [%d, %d) exceed ..." | `cluster` -> `representation` |
| D12 | renderer/controller notes | "geometry upload failed for cluster %d: ...", "cluster %d filter needs atreeviewer.render.channels" | "... for representation %d ...", "representation %d filter ..." |
| D13 | debug overlay notes | "cluster_bounds: %d draws have no usable box", "cluster_bounds: no resolved draw to bound", "selection_hull: none of %s matches a cluster or node", "selection_hull: no selection, hulling every cluster" | `representation_bounds:` / "... matches a representation or node" / "... hulling every representation" |
| D14 | `ui/viewport_tab.py` debug-layer menu | built from the controller's offered layer list (`facade_value(facade, ("debug_layers_offered", "debug_layers"))`), so B03 renames the entry; that fallback tuple is another C-note instance and collapses to one name | `representation bounds` |
| D15 | shader comments | `common.wgsl` "// 0 = part, 1 = assembly", "// cluster lod error, voxel box size", `struct DrawParams.cluster`; `voxel.wgsl` and `voxel_compute.wgsl` header comments | `// 0 = representation, 1 = assembly`, `// representation lod error ...`, `rep_index: i32`, "one voxel representation and one mesh representation" |
| D16 | `docs/FORMAT.md` section 6 heading + body | "Spaces: part versus assembly"; 57 `cluster` mentions; `instance_of_cluster` and `part_of_mesh_cluster` named in prose | "Spaces: representation versus assembly" under W5; 2 `part` prose mentions become W3-marked; the ownership paragraph is rewritten to the A54/A55/A52 API (dev8 owns the file) |
| D17 | `docs/FORMAT.md` section 4 headings | `### PackedInstance (56 bytes)`, `### PackedCluster (64 bytes)` | W2 form, e.g. `### Representation record (64 bytes; builder source name: `PackedCluster`)` |
| D18 | `docs/CONTRACT.md` | 186 lines mentioning `cluster`, 199 token occurrences; rulings 10.1 (key freeze), 10.6 (sibling key rule), 10.12, 10.67, 10.71 quote keys | viewer vocabulary per W6; the key lists follow B06/B17/B27/B28 (one owner, TBD) |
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
representation_space(index: int) -> str           # SPACE_REPRESENTATION or SPACE_ASSEMBLY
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
`voxel_cluster_indices` (they become `representations` and
`voxel_representation_indices`).

`AtreeResource.representations` stays the *node* form and `representation(index)`
the *row* form. The pair reads unambiguously because one takes a node and one takes
an index, and it is the reason the short register in 1.4 exists.

### 3.2 `atreeviewer.core.model`

```
SPACE_REPRESENTATION: str = "representation"      # Q1
SPACE_ASSEMBLY: str = "assembly"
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
the same shape -- see Q3.

### 3.3 The ownership queries that replace the `part_index` hole

v3 answered "which source mesh is this?" from `instances["part_index"]`. v4 has no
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

The `resource.clusters["num_tris"]`-style numpy field reads (`num_tris`,
`num_voxels`, `num_bricks`, `lod_error`, `flags`, `decode_info_index`,
`first_material_range`, `num_material_ranges`, `position_offset`, `index_offset`,
`attribute_offset`, `attribute_stride`, `voxel_attribute_offset`,
`voxel_attribute_stride`, `brick_offset`) keep their spelling. They are the builder's
record fields and W2/W4 govern them; renaming `num_tris` to something viewer-shaped
would break the mapping to the C++ source that the format document is written against.

--------------------------------------------------------------------------------
## 4. Per-file workload

Measurement basis, so this reconciles with the 1696/304 figure quoted in the task
instead of contradicting it silently. Counted with `py` and `grep` on `dev/2` at
`c04c55f`, `__pycache__` excluded:

* `atreeviewer/`: 974 lines contain `cluster`; 1248 `cluster` token occurrences;
  25 domain-`part` token occurrences.
* `tests/`: 1234 lines contain `cluster`.
* `tools/`: 55 lines contain `cluster`.
* tree total: 2263 lines / 2916 `cluster` tokens, plus 80 domain `part` tokens.

So the real scale is roughly 2996 domain token occurrences, about 1.8x the 1696 estimate,
and about 1.9x if the estimate counted lines and the estimate was product-only. Most of
the gap is `tests/`, which the estimate appears to have measured lightly: `test_core_format.py`
alone carries 623 tokens.

Measured two ways per file, because they answer different questions. **lines** counts lines
containing at least one `cluster` token (the number of edits a reader can audit).
**tokens** counts occurrences (the number of names that must actually change).
**P1/P2** counts the domain `part` tokens from section 1.3, excluding English prose.
`devN` marks a file another member owns this round; the numbers are given so that
owner can plan, and so nobody has to re-measure.

| file | lines | tokens | P1/P2 | owner | risk |
| --- | --- | --- | --- | --- | --- |
| `tests/test_core_format.py` | 438 | 623 | 13 | test | largest single file; pins `NODE_SUMMARY_KEYS`, `CLUSTER_SUMMARY_KEYS`, `CORE_REPRESENTATION_ROW_KEYS` as literal sets, and builds `projection_cluster_table` structured arrays by field name. String assertions on error text (D10) must move with `core` or the tests fail for the wrong reason |
| `atreeviewer/core/resource.py` | 143 | 199 | 10 | dev1 | owns A43..A72; `_check_cluster` is the guard every accessor routes through, so a half-renamed guard silently admits an out-of-range row |
| `atreeviewer/core/model.py` | 148 | 182 | 8 | dev1 | owns A09..A42; `__slots__` are strings, so a missed slot turns into `AttributeError` at first projection build, not at import |
| `tests/test_channels_synthetic.py` | 184 | 253 | 2 | test | synthetic fixtures call `add_mesh_cluster`/`add_part` (A114..A118) |
| `atreeviewer/cli/controller.py` | 120 | 170 | 3 | (shared) | 4329 lines; `node_row` is the key producer for B06..B20 and `describe` for B16 |
| `atreeviewer/cli/_fallback.py` | 113 | 154 | 4 | dev6 | must keep member parity with `resource.py`, and its `_cluster_owner` dict caches space strings (A09) |
| `tests/test_render_voxel.py` | 122 | 135 | 5 | test | asserts `pack_draw_params(space="part")` lane 21 and `part_view[21] == 0`; the local name `part_view` (A-level, test-only) collides visually with P4 -- rename to `local_view` |
| `tests/test_cli_end_to_end.py` | 120 | 179 | 2 | test | `NODE_SUMMARY_KEYS`, refuses-the-cluster-argument cases, `published_cluster` assertions |
| `tests/test_render_channels.py` | 105 | 115 | 2 | test | channel catalog key `voxel_cluster` (B19), `cluster_is_voxel` (A97) |
| `atreeviewer/ui/facade.py` | 107 | 138 | 0 | (shared) | `REPRESENTATION_KEYS` (B27) and `HIERARCHY_BUNDLE_KEYS` (B28) are the frozen boundary sets; `getattr(projection, "rep_cluster")` reads the name as a *string*, so a missed one degrades the bundle silently instead of raising |
| `tests/fixtures/synth_atree.py` | 70 | 97 | 11 | dev4 | builder API (A114..A124) plus `INSTANCE_DTYPE` `part_index` deletion; `FORMAT_VERSION` moves 3->4 and `ELEMENT_SIZES` loses 4 bytes at index 1 in the same file |
| `atreeviewer/render/geometry.py` | 60 | 67 | 0 | (shared) | `pack_draw_params` lane table: renaming the keyword is free, moving lane 29 is not |
| `tests/test_material_columns.py` | 55 | 58 | 0 | test | per-cluster material assertions |
| `atreeviewer/render/renderer.py` | 46 | 55 | 0 | (shared) | `_Draw.cluster` feeds the debug overlay key and the cull note |
| `atreeviewer/render/channels.py` | 38 | 45 | 0 | (shared) | catalog key B19; `cluster_bounds` appears in a disclosure note |
| `tests/test_render_debug.py` | 36 | 38 | 0 | test | asserts the literal layer id and the note prefixes (D13) |
| `atreeviewer/render/voxel_compute.py` | 31 | 32 | 0 | (shared) | docstrings only plus local bindings |
| `atreeviewer/render/voxel.py` | 29 | 29 | 0 | (shared) | docstrings and error strings |
| `tests/test_ui_app.py` | 31 | 35 | 1 | test | outliner badge/tooltip text assertions (D06/D07) |
| `tests/fixtures/synth_assets.py` | 24 | 29 | 13 | dev4 | fixture part vocabulary (A125) |
| `atreeviewer/core/container.py` | 17 | 21 | 1 | dev3 | `__all__`, the dtype-table assertions `ARRAY_ELEMENT_SIZES[1] == INSTANCE_DTYPE.itemsize == 56`, and `DOCUMENTED_OFFSETS` all move with the v4 header at once |
| `tests/test_ui_docks.py` | 26 | 28 | 0 | test | dock tests reference representation refs, not keys |
| `atreeviewer/render/debug_overlay.py` | 41 | 43 | 0 | (shared) | `cluster_bounds` is a dict key, a palette key, a note prefix and a docstring heading -- four copies of one string |
| `atreeviewer/cli/protocol.py` | 3 | 3 | 0 | (shared) | small but load-bearing: `COMMANDS` and `DEBUG_LAYERS` are compared against README and `test_static_rules.py` mirrors |
| `tests/test_format_synthetic.py` | 26 | 34 | 2 | test | |
| `atreeviewer/ui/hierarchy_outline.py` | 39 | 52 | 0 | (shared) | badge text D06, `QAction.setData(cluster)` is what the menu routes on -- a display-only rename here changes no behaviour, but `outlineRepMenu` objectName and `representation_ref` already use the new word |
| `atreeviewer/render/_fake.py` | 20 | 24 | 1 | (shared) | `"mesh_cluster_index"` appears both as a dtype field name string and as an `if ... in settable` string check -- the string form is invisible to an identifier rename |
| `tools/visual_acceptance.py` | 14 | 16 | 1 | (shared) | C06 manifest keys; frame names `04_switch` unchanged |
| `tests/test_cli_empty_session.py` / `test_cli_vram_pressure.py` / `test_static_rules.py` / `selftest.py` | 2..4 each | 2..4 each | 0..2 | test | `test_static_rules.py` reads constant *names* out of files by `ast`, so its string literals must be updated in the same commit as the constants they name |
| `atreeviewer/render/shaders/common.wgsl` | 5 | 5 | 1 | (shared) | 1 real field (A113) + 4 comment mentions; **line 623 "clusters the normals" is the English verb and must not be renamed** |
| `atreeviewer/render/shaders/voxel_compute.wgsl` | 14 | 14 | 0 | (shared) | comments only |
| `atreeviewer/render/shaders/voxel.wgsl` | 6 | 7 | 0 | (shared) | comments only |
| `docs/FORMAT.md` | 46 | 57 | 2 | dev8 | W1..W7 apply |
| `docs/CONTRACT.md` | 186 | 199 | 11 | TBD | 518 KB; grep-driven pass only, never whole-file rewrite |
| `docs/ARCHITECTURE.md` | 15 | 15 | 0 | TBD | |
| `README.md` | 19 | 22 | 3 | TBD | D19: the JSON samples are literal and the static-rule mirror test is exact |
| `atreeviewer/core/decode.py` | 5 | 6 | 0 | dev1 | docstrings only |
| `tools/_nvab.py`, `tools/_nvdata.py`, `tools/_scan.py` | 3..11 | 3..12 | 0 | scratch | ad-hoc probes; they read the old header and dtype names and will simply stop being useful |

Cross-cutting risks worth naming:

* **WGSL <-> CPU.** `DrawParams` is packed positionally into 32 lanes
  (`view[29] = cluster`). Renaming the WGSL field and the `pack_draw_params` keyword
  is safe; touching lane order is not. The 128-byte size and the 32-lane count are
  asserted elsewhere, so the rename must be name-only and the assertions must keep
  their numbers. Nothing in `mesh.wgsl`, `voxel.wgsl` or `voxel_compute.wgsl`
  dereferences `.cluster` today, so the field rename touches no shader statement --
  contrary to the initial estimate of "14 hits" in `voxel_compute.wgsl`, all 14 are
  comments.
* **String-named members.** `getattr(projection, "rep_cluster")`,
  `if "mesh_cluster_index" in settable`, `_plain_list(getattr(...))` and the
  `first_of(row, (...))` key tuples hide the identifiers from an AST-driven rename.
  A pass over `"rep_cluster"`, `"clusters_own"`, `"mesh_cluster"`, `"part"`,
  `"cluster"` as *quoted* strings is mandatory, and `test_static_rules.py` reads
  constants by name from source text, so it belongs to the same commit.
* **Test budget.** `tests/selftest.py` enforces a 50 s wall clock on the delivered
  tier (contract 10.8) and `FULL_BUDGET_S = 120.0` on the full tier. This rename adds
  no work at runtime, but it will land beside the v4 decode changes, and the ordering
  rule of 10.8 is that a run which stops at its budget measured a prefix, not the
  tier. Renaming `add_part`/`add_instance` signatures in `synth_atree.py` changes
  every synthetic fixture, which is the part most likely to add fixture-build time.
  Re-measure the delivered tier after the fixture change, not after the rename.
* **`check_ascii`.** `tests/test_static_checks.py::test_everything_is_ascii` covers
  `.md` files, so `NAMING.md` and every doc pass must stay ASCII.

--------------------------------------------------------------------------------
## 5. Mechanical rules for the rename

These exist because the failure mode of a 3000-token rename is a silent partial pass.

1. **Longest first, and never bare words.** Rewrite compound identifiers before any
   prefix is shortened: `part_of_mesh_cluster`, `instance_of_cluster`,
   `mesh_cluster_index`, `voxel_cluster_indices`, `material_ids_of_cluster`,
   `is_voxel_cluster`, `cluster_summary`, `cluster_space`, `cluster_count`,
   `CLUSTER_FLAG_VOXEL`, `CLUSTER_DTYPE`, `SPACE_PART`, `clusters_own`, `rep_cluster`,
   `cluster_bounds` -- only then a bare `cluster` token pass.
2. **Never sed `part`.** Every P1/P2 site is named in section 2.A by file and
   identifier. A word-boundary `part` rewrite destroys `apart`, `partial`,
   `partially`, `partition`, `counterpart`, `party`, `rpartition`, `parts_lost_below`
   in the sense of "rows", the command splitter's local `parts`, and roughly 300 lines
   of prose.
3. **Never sed `cluster` either.** Exactly two occurrences today are English, and both
   must survive: `render/shaders/common.wgsl:623` ("t > 1 clusters the normals on the
   axis", a verb) and `tests/test_ui_app.py:2672` ("clustering at one edge of the
   load"). Every other `cluster` token in the tree is the retired noun.
4. **Quoted-name pass last, and separately.** Section 4's string-named members get
   their own sweep over quoted literals, then `grep -rn '"cluster\|"part\|_cluster\|_part'`
   must return only P4 prose.
5. **Acceptance gates.** A run is complete when all three hold, in this order.

   G1 -- product and test code carry no cluster noun:

   ```
   grep -rniIE 'cluster' atreeviewer tests tools \
     | grep -vE 'common\.wgsl:623|test_ui_app\.py:2672'
   ```

   returns nothing. (`NAMING.md` is excluded everywhere below: it is the table that
   spells both sides of every pair.)

   G2 -- no retired part identifier survives:

   ```
   grep -rnIE '(^|[^A-Za-z0-9_])(part_index|add_part|mesh_owner_part|owner_part|_part_ids|part_of_mesh_cluster|instance_of_cluster|SPACE_PART)([^A-Za-z0-9_]|$)' atreeviewer tests tools
   ```

   returns nothing.

   G3 -- docs carry the retired word only in an allowed form: every remaining
   `Cluster` under `docs/` outside this file is inside a backticked builder symbol or a
   W3 sentence, so

   ```
   grep -rniIE 'cluster' README.md docs/ARCHITECTURE.md docs/FORMAT.md docs/CONTRACT.md \
     | grep -viE 'PackedCluster|AssemblyTreeDefinitions|as the builder names it'
   ```

   returns nothing, and FORMAT.md section 6's single W5 acknowledgement is the only
   `part space` left in the tree.

   Then `py tests/selftest.py` passes inside the delivered tier's guard.

   Baselines of the three greps on `c04c55f`, run before this document was written, so
   the gates are known to detect something: G1 2263 lines, G2 55 lines, G3 264 lines.
6. **One commit per layer, in dependency order:** container (dev3) -> model ->
   resource -> fixtures (dev4) -> cli protocol/controller/_fallback (dev6) -> render
   -> ui -> shaders -> tests -> docs. A layer renamed ahead of its callee is an
   import-time failure for the member working in parallel.
7. **Do not add aliases.** No `cluster = property(representations)`, no
   `part_of_mesh_cluster = representation_owner_node`, no dual key reader. The rule
   "old format is retired, no compatibility" extends to names.

--------------------------------------------------------------------------------
## 6. Open questions for the leader

Adjudication needed before any implementation member starts. Ordered by how much
downstream code each one moves.

Q1. **The value of the first space name.** `cluster_space()` returns `"part"` or
    `"assembly"`. Proposal: `"representation"` / `"assembly"`. Alternatives, all of
    which read worse in the JSON and in the shader comment: `"local"`, `"node"`,
    `"object"`. Objection to the proposal: `"space": "representation"` is a strange
    collocation, and `node` is actively wrong because a shared mesh representation is
    one frame for several nodes. This string is emitted by `node_summary`, `describe`,
    `representation_summary`, `pack_draw_params` and the facade fallbacks, so it is the
    single highest-fan-out value in the change. Ruling requested.

Q2. **The on-disk array name in `info` output.** `ARRAY_NAMES` currently reports
    `clusters` and `voxel_cluster_indices` as JSON keys under `counts` and `arrays`.
    These name file sections, not viewer objects. Proposal: rename anyway
    (`representations`, `voxel_representation_indices`) and let FORMAT.md section 3 be
    the place that ties the viewer array name to the builder's `kArrayCount` order.
    The alternative -- "on-disk array names keep the builder spelling" -- is consistent
    with the dtype-field rule in 3.5, and the two rules currently disagree. Ruling
    requested on which side the consistency lives.

Q3. **Full owner list versus scalar owner.** `representation_nodes(index)` returning
    *every* referencing node needs a new CSR pass at load time; today only the
    first-claimer is kept (`cluster_owner_nodes`, plus a `space < 0` guard in
    `_fill_voxel_space`). `representation_owner_node` alone is nearly free.
    Proposal: both, with `representation_nodes` built once in `HierarchyIndex`.
    Cost: one more array pair in a load path whose timing is pinned in README's
    performance section. If the leader prefers zero added load cost, drop A55 and let
    callers that need the full list walk the projection. Ruling requested.

Q4. **Behaviour change in `representation_owner_instance`.** `instance_of_cluster`
    answers for mesh representations only and always returns `None` for a voxel row,
    because the owner instance was written in the mesh branch only. The new
    definition (3.3) answers from the owner node, so an *internal node's* voxel proxy
    still returns `None` (no instance) but a *leaf's* voxel representation now returns
    that leaf's instance where it used to return `None`. That is a real semantic
    change, not a rename, and `tests/test_render_voxel.py` and `test_core_format.py`
    assert the old shape. Proposal: accept the change, since the old asymmetry was an
    artifact of `part_index`. Fallback: keep mesh-only and document the hole. Ruling
    requested.

Q5. **Delete the multi-key readers.** Section 2.C's rule C-note removes fallback
    tuples such as `("space", "cluster_space")` and `("mesh_cluster", "part")`. These
    exist to survive a controller that answers the old way; deleting them is what the
    "no compatibility" ruling demands, but it also removes the only place the UI
    tolerates a degraded third-party controller. Confirm the deletion is intended, or
    say whether the readers survive with new spellings.

Q6. **The `pick` grammar wording.** `pick [index-or-label]` currently resolves
    label, then kind, then list index, then representation (was cluster) index. Should
    the documented token become `<index|kind|representation-index|label>`, or stay
    `<index-or-label>` with the representation-index case documented in prose only?
    Renaming the token is a grammar change that `test_static_rules.py` mirrors against
    README; keeping it is a wording compromise. Proposal: keep the token, fix the prose.

Q7. **`describe` key `cluster` versus `representation`.** The reply already contains
    `node_summary.default_representation` and the request argument is called
    `representation` in `COMMANDS`. Renaming the top-level `cluster` key to
    `representation` yields a reply where `representation` (an index) sits next to
    `representation_summary`. Proposal: `representation` holds the index, matching
    B06's `representation_index` value type but keeping the short key, because
    `describe`'s sibling `node` key is also a bare index. Alternative: `representation_index`
    for both, at the cost of `{"node": 3, "representation_index": 7}` next to
    `"node_summary"`. Ruling requested; it changes README's literal samples.

Q8. **`parts_lost_below` in the acceptance manifest.** Its `parts` means truncated
    outline rows, which makes it P4, but it lands in a JSON document beside
    `rep_count` where a reader will assume the retired term. Proposal: rename to
    `rows_lost_below` in the same pass. It is a persisted key (C06), so this is the
    one place the rename does change an on-disk schema, and the manifest has no
    version field. Ruling requested.

Q9. **Whether the LOD rank wording in `voxel_label` moves now.** "Coarse to fine
    rank" in D02 is exactly the claim dev7's `order_impact.md` is investigating,
    because the v4 comment says fine-to-coarse with LOD0 finest. `voxel_label`
    currently prints the rank in sorted-descending-`lod_error` order, which is the
    old rule. Proposal: NAMING.md leaves D02's string untouched and the rank
    semantics go to dev7, so this document stays naming-only. Confirm, or the label
    format needs a ruling here.

Q10. **Badge format.** D06 proposes `"vox #7"` / `"mesh #7"`. The bare number is the
    representation index, which is an implementation detail a user cannot type
    anywhere except `pick`, and `visual_acceptance.py` pixel-compares the badge text
    against `tools/pixel_baseline/02_hierarchy_outliner.png`. Alternatives: keep the
    index but drop the word (`#7`), or show the LOD error instead. Ruling requested,
    because a badge change invalidates a pixel baseline and a wording change does not.

--------------------------------------------------------------------------------
## 7. Explicitly out of scope

* Header size 240 -> 168, `format_version` 3 -> 4, `ARRAY_ELEMENT_SIZES` index 1
  56 -> 52, and the removal of `builder_version`, `max_cluster_bricks`,
  `part_index` and the tail pad: dev3 (`core/container.py`) and dev4
  (`tests/fixtures/synth_atree.py`).
* Voxel span ordering coarse-to-fine versus fine-to-coarse: dev7
  (`docs/order_impact.md`).
* Whether the shipped asset scan recurses into `assets/yoshino_cherry_01/2026.6.5`:
  the user ruled "top level only"; `resource.find_assets` already globs one level,
  and that is a behaviour change, not a naming one.
* The retired-format rejection path itself (`SUPPORTED_FORMAT_VERSIONS`, the error
  text a v3 file produces): dev3, then dev5's gap list.
