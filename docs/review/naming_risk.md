# Naming migration risk review: retiring `part` / `cluster` for `representation`

Reviewer: 2 (independent, external-behaviour and compatibility angle).
Baseline: `c04c55f` on `main`, read from the root checkout. No product file was
modified by this review; the only files written are this report and throwaway
probes under the gitignored `cache/`.
dev2 owns `docs/NAMING.md`; this document deliberately does **not** propose
names. It measures what breaks, how loudly, and where a rename would be silent.

Method: static enumeration with a Python tokenizer (so identifier hits are
separated from string-literal and comment hits), one live CLI session against a
real shipped asset, one live read of the persisted window-layout store, and
micro-experiments against the real `render.geometry` / `ui.facade` code paths.
Every claim below has a file:line or a reproducible command.

---

## 0. Size of the blast radius (measured, not estimated)

Token occurrences of the retired vocabulary in `atreeviewer/`, `tests/`,
`tools/` (`.py` + `.wgsl`), classified by what a rename script would touch:

| bucket | `cluster*` | `part*` | ambiguous (`apart`, `partition`, ...) |
|---|---|---|---|
| identifier / code | 1756 | 196 | 12 |
| string literal (incl. docstrings) | 993 | 228 | 69 |
| comment | 168 | 40 | 50 |
| **total** | **2917** | **464** | **131** |

File coverage: 33 of 52 product source files, 19 of 20 test files.
Heaviest single files: `tests/test_core_format.py` (623 cluster hits),
`atreeviewer/core/resource.py` (199), `atreeviewer/core/model.py` (182),
`atreeviewer/cli/controller.py` (170), `tests/test_cli_end_to_end.py` (179).

Assertions that would have to move with the rename: **319 `assert*` lines in
`tests/` mention `cluster`**, **28 mention a standalone `part`**. In the two CLI
files the leader named: `tests/test_cli_end_to_end.py` 120 cluster lines of
which 58 are assertions; `tests/test_cli_empty_session.py` 4 cluster lines, 0
assertions (that suite is almost key-name free, so it is the cheapest one).

`"cluster"` as a bare string literal: 76 in product code, 103 in tests.

---

## 1. Findings, ordered by impact

### F1 (highest) - The `space` value `"part"` is a live branch condition; renaming it fails silently and mis-places geometry

`space` is not a synonym of `part`-as-record and not a synonym of
representation. It is a two-valued coordinate-space tag whose values are the
strings `"part"` and `"assembly"`:

- `atreeviewer/core/model.py:25` `SPACE_PART = "part"`; produced at
  `model.py:410-429` (`space_name`).
- `atreeviewer/cli/controller.py:1474` `space = str(getattr(geometry, "space", "part"))`
  and `controller.py:1485` `if space == "part": transform = node_transform(node)`.
- `atreeviewer/render/geometry.py:829` `space: str = "part"` (default argument),
  `geometry.py:885` `view[21] = 1 if str(space) == "assembly" else 0`,
  `geometry.py:1303` `space=str(getattr(geo, "space", "part"))`,
  `geometry.py:1426` `if space == "assembly": return identity`.
- `atreeviewer/ui/facade.py:2075`, `:2103`, `:2434` write/read the literal.
- `atreeviewer/cli/_fallback.py:352`, `:638-648` reimplement the same rule with
  the same literals.
- `atreeviewer/render/shaders/common.wgsl:67` documents lane 21 as
  `0 = part, 1 = assembly`.
- `docs/FORMAT.md:360` section 6 is titled "Spaces: part versus assembly".

Trigger and measured effect: two of these tests are *positive equality on
`"part"`* (`controller.py:1485`) and two are *positive equality on
`"assembly"`* (`geometry.py:885`, `:1426`). A rename that changes the `"part"`
value on the producer side only flips `controller.py:1485` to the false branch,
so a part-space representation is drawn with the identity transform, and flips
nothing in the packer, because the packer's `else` branch is the part encoding.
Reproduced against the real code:

```
py -c "from atreeviewer.render.geometry import pack_draw_params; import numpy as np; \
       I=np.eye(4,dtype=np.float32); \
       print([int(pack_draw_params(I, space=s).view(np.uint32)[21]) \
              for s in ('part','assembly','representation','local','')])"
[0, 1, 0, 0, 0]
```

Any replacement string packs exactly like `part`: no exception, no log line, no
test-visible refusal - a wrong transform on screen. `docs/FORMAT.md` and the
builder both keep calling this space "part space", so the value is also the one
the documentation matches.

Recommendation (minimal): the rename must **not** touch the `space` *values*.
Keep `"part"` / `"assembly"` as wire/UI-visible enum strings, or, if the team
insists on new wording, treat it as a value-format change: change the packer to
a table lookup that raises on an unknown value, and rename in the same commit
on both sides. Say so explicitly in `docs/NAMING.md`, because a
`cluster -> representation` table applied to `part` will hit
`SPACE_PART`, `part_of_mesh_cluster`, `mesh_owner_part`,
`instances["part_index"]` and the string `"part"` by construction.

### F2 - 56 defensive name lookups convert a missed rename into a wrong answer instead of an error

`getattr(..., "<old name>", default)` and `dict.get("<old name>", default)` are
used on purpose at every layer boundary. Counts in `atreeviewer/`:

- 32 `getattr(..., "cluster"|"part"|"clusters"|"part_index"|"space", ...)`
- 24 `.get("cluster"|"part"|"clusters"|"voxel_clusters"|"mesh_cluster"|...)`
- 17 direct `row["cluster"]`-style indexings

Representative sites, all of which degrade rather than raise if the producer is
renamed and the consumer is not:

| site | what it silently returns |
|---|---|
| `render/geometry.py:1236`, `:1245`, `:1275` | GPU buffer labels all become `atree-verts--1`; per-cluster attribution in vendor captures is gone |
| `render/geometry.py:562`, `:713`, `:792`, `:1301` | error text and the `DrawParams.cluster` lane carry `-1` |
| `render/voxel.py:144-165`, `:348-362` | every upload diagnostic says `cluster -1` |
| `render/voxel_compute.py:764-821` | bucket diagnostics lose the draw identity |
| `render/renderer.py:1331-1341` | the frame-evidence key collapses, so two draws look like one |
| `render/channels.py:517` `int(getattr(cluster, "cluster", cluster))` | a renamed `RepresentationId` is fed to `int()` instead of its id |
| `ui/facade.py:3381` `_cluster_kind` / `:2949` | see below |
| `cli/controller.py:849`, `ui/facade.py:1014`, `:1069` | `info` simply omits `clusters`, `voxel_clusters`, `mesh_clusters` |

Measured with the real functions:

```
py -c "from atreeviewer.ui import facade as F; \
 old={'mesh_cluster':7,'voxel_clusters':[8,9],'part':7,'space':'part'}; \
 new={'mesh_representation':7,'voxel_representations':[8,9],'representation':7,'space':'part'}; \
 print(F._cluster_kind(old,7), F._cluster_kind(new,7), \
       F._positive(F.first_of(old,('mesh_cluster','part'),None)), \
       F._positive(F.first_of(new,('mesh_cluster','part'),None)))"
mesh unknown 7 None
```

`_cluster_kind` answers `"unknown"` and the part read answers `None`. No
exception anywhere; the badge menu renders the wrong tick and the status line
says "unknown".

Recommendation: the rename commit must include a sweep for
`getattr\([^,]+, "(cluster|clusters|part|part_index|space)"` and
`\.get\("(cluster|part|...)"` and delete the default where the value is not
genuinely optional. `tests/test_static_checks.py` has no rule against this today;
adding one cheap grep-level guard is the difference between a broken build and a
mis-drawn tree.

### F3 - The facade probe list is a name contract with a *documented* silent failure

`atreeviewer/ui/facade.py:162-174` `facade_call` returns `None` when the target
implements none of the candidate names. `docs/CONTRACT.md:793-799` (ruling 10.2)
records the symptom verbatim: the twelve probed names include
`cluster_summary`, and when they were missing "the render menu came back as
`{'color': {}, 'layers': {}}`". `tests/test_cli_end_to_end.py:113-133`
(`CONTROLLER_FACADE_NAMES`) pins that same list and says "a miss is silent: the
menu simply stays empty".

So renaming `HeadlessController.cluster_summary`
(`cli/controller.py:3688`), `chosen_cluster` (`:1447`, probed by name at
`ui/facade.py:3025`) or `AtreeResource.cluster_summary`
(`core/resource.py:765`-ish, probed at `cli/controller.py:3765`) without moving
the probe strings produces an empty menu / empty HUD, not a traceback. The same
class of silence applies to `ui/facade.py:826`
`first_of(item, ("space", "cluster_space"), "")` and `:2949`
`first_of(row, ("mesh_cluster", "part"), None)`: these alias tuples *are* the
tolerance mechanism, and the "no compatibility" decision means they must be
rewritten to the new name in the same commit, not extended.

Recommendation: keep exactly one alias tuple per boundary field during the
migration commit and delete them in a follow-up commit, or accept that
intermediate commits are red. Do not rename a probed method in a commit that
does not rename its probe list.

### F4 - The repo's own gates forbid a transitional dual-key period

`tests/test_cli_end_to_end.py:3183` and `:3334` assert **exact** key sets:

```
self.assertEqual(sorted(nested), sorted(CORE_REPRESENTATION_ROW_KEYS))
self.assertEqual(sorted(self.controller.default_representation(2)), sorted(REPRESENTATION_ROW_KEYS))
```

with `CORE_REPRESENTATION_ROW_KEYS = ("node","cluster","kind","label","lod_error","is_voxel")`
at `:108` and `REPRESENTATION_ROW_KEYS = ... + ("space",)` at `:109`. Adding a
`representation` key while keeping `cluster` fails these assertions; so does the
reverse. `ui/facade.py:634` `REPRESENTATION_KEYS` and
`docs/CONTRACT.md:783-785` freeze the same seven names.

Consequence for the leader's plan: "no backward compatibility" is actually the
*only* shape the existing tests allow, which is good news for the decision
itself. But it means the representation-row rename is one indivisible change
across `core` -> `controller` -> `facade` -> `tests` -> `README` ->
`CONTRACT.md`, and the split in section 4 must respect that.

### F5 - Externally observable CLI surface (measured from a live session, not from grep)

A real `python -m atreeviewer.cli --json-stdio` session over
`assets/yoshino_cherry_01/2026.6.5/Tree_Yoshino_Cherry_01_D.atree` with
`load / info / nodes 2 / representations 1 / describe 1 / pick 1 1 / node draw 1 / channel / stats`
emits these reply key paths containing the retired vocabulary (27 leaf keys,
grouped):

```
data.cluster                     data.cluster_summary            data.clusters
data.counts.clusters             data.counts.voxel_cluster_indices
data.items[].cluster             data.items[].mesh_cluster       data.items[].part
data.items[].voxel_clusters      data.items[].representations[].cluster
data.mesh_clusters               data.voxel_clusters             data.parts
data.published_cluster           data.state.debug_layers.cluster_bounds
data.node_summary.{mesh_cluster, part, voxel_clusters, default_representation.cluster}
data.cluster_summary.{cluster, ...}  (27 keys under it, incl. owner_instance, owner_node, space)
```

and the `info` array table reports the *wire* array names verbatim, because they
come from `core/container.py:40 ARRAY_NAMES`:

```
1 instances 146 56     3 voxel_cluster_indices 922 4     4 clusters 167 64
```

Two hard points for `docs/NAMING.md`:

1. `ARRAY_NAMES` mirrors the builder (`kArrayClusters`,
   `kArrayVoxelClusterIndices` in
   `AssemblyTreeResources.cpp:42-53`). Renaming them in the viewer makes `info`
   stop describing the file, and `core/resource.py` reads the payload views by
   those dict keys (`resource.py:115`, `:119`) plus the dtype field names
   `nodes["mesh_cluster_index"]` (`model.py:306`, `:634`) and
   `instances["part_index"]` (`model.py:342`). That layer should be explicitly
   **excluded** from the rename, or `docs/FORMAT.md` and the reader stop sharing
   a vocabulary with the file they read.
2. Command *names* are already clean: `protocol.py:34-60` has no `cluster` or
   `part` verb, and `repl.py:31-46` has no such option. What is left externally
   is (a) two help strings - `protocol.py:40` "cluster summary" and
   `:49` "how voxel clusters are drawn" - both echoed verbatim by the `help`
   command and documented in `README.md:137` and `:146`; (b) the `pick`/`describe`
   reply keys above; (c) the user-typed debug layer token; and (d) one label
   format. So the leader's "CLI command names must be renamed" premise is
   already satisfied and needs no change.

`pick` round-trips a label the user may type (`cli/controller.py:1137-1187`
resolves exact label first). The resource path builds it at
`core/model.py:1065-1071` as `"node %d voxel LOD %d (%.4f)"` - no old
vocabulary - but the two fallbacks do embed it:
`cli/controller.py:1080` `"node %s %s cluster %s"` and
`ui/facade.py:2998` `"node {0} {1} cluster {2}"`. Verified live:
`representations 1` returned `'node 1 voxel LOD 0 (0.0659)'`. The two fallback
formats must be unified with the real one in the same commit, otherwise the
same asset yields two different label spellings depending on whether a core
resource is present.

### F6 - `cluster_bounds` is frozen public API in three copies and is user-typed

- `cli/protocol.py:78 DEBUG_LAYERS`, `render/channels.py:644-650
DEBUG_LAYER_NAMES` (comment at `:640`: "Names are public API for the UI and the
CLI `debug` command; contract 9.2 freezes the set to exactly these six"),
`render/debug_overlay.py:79` palette key, consumed at `:565`, `:577-585`, and
`render/renderer.py:1629`.
- It reaches the user three ways: the `debug cluster_bounds on` command line,
the Render > Debug layers menu entries (`ui/main_window.py:333` builds them from
the offered names, and `render_menu_state()` at `:556` returns them as dict keys),
and the HUD chips (`ui/viewport_tab.py:430-440`).
- 13 literal `"cluster_bounds"` occurrences in `tests/`
(`test_render_debug.py:381,707,730,804,818,831,844,1095,1144,1202,1400`,
`test_render_channels.py:1319`), including `REAL_REQUIRED_LAYERS` at
`test_render_debug.py:1400`, plus error-note text assertions on
`"cluster_bounds: %d draws have no usable box"` (`debug_overlay.py:579`).

Effect of renaming it: any user script or saved key binding that sends
`debug cluster_bounds` gets `unknown debug layer` (loud, which is acceptable
under "no compatibility"), but every note-text assertion must move in lockstep.
This is the one item where the rename is genuinely user-visible in the UI, so it
should be its own commit.

### F7 - Persistence: measured, and the leader's premise does not hold

The **only** thing the product writes to disk for the window is five QSettings
values. `ui/dock_manager.py:66-73`: `_ORG="PerLeafLab"`, `_APP="ATreeViewer"`,
`dock/state`, `dock/version`, `dock/layout_mode`, `dock/visible`, `dock/order`.
There is no session archive: the product writes no JSON state file (only
`core/materials.py:979 save_preset`, whose payload is material names and
PARAM_SPEC keys; `core/materials.py` contains **zero** `cluster` hits and no
`part` key).

Real read of this machine's live store (registry, read-only), plus a replay of
`DockManager.restore()` against a copy in an INI file
(`cache/tmp_rename_probe.py`, `QT_QPA_PLATFORM=offscreen`):

```
dock/version      = '5'          contains 'cluster': False / 'part': False
dock/layout_mode  = 'tabs'       contains 'cluster': False / 'part': False
dock/order        = ['viewport:1', 'hierarchy:2', 'material:3']   False/False
dock/visible      = (same)                                        False/False
dock/state        = QByteArray(917 chars)                          False/False

CASE A archive as saved            restore() True   order kept        note: none
CASE B ids renamed, version same   restore() True   order rewritten to
                                                 ['hierarchy:2','material:3','viewport:1']
                                   note: "the archive described 2 of 3 panels this window
                                   has (viewport:1 were never named); the arrangement was
                                   rebuilt from the 'tabs' mode"
CASE C version bumped (stored 5, product 99) restore() False, archive dropped at
                                              dock_manager.py:1048-1055
```

Conclusions:

1. Panel ids are `"{kind}:{counter}"` from `dock_manager.py:327` with kinds
`viewport | hierarchy | material` (`:43 DEFAULT_AREAS`). **None contains the
retired vocabulary**, so the layout archive survives the rename untouched and
needs no migration. Renaming these *kinds* is out of scope and should be stated
as forbidden in `docs/NAMING.md`.
2. If a kind is renamed anyway and `LAYOUT_VERSION` (`:87`, currently 5) is not
bumped, the outcome is CASE B: **`restore()` returns True, nothing is reported to
the user**, and the only trace is `DockManager._restore_note`, surfaced nowhere
except `main_window.py:1776` snapshot key `layout_note`. The user silently loses
their saved order and geometry, and the next write persists the new default.
3. If `LAYOUT_VERSION` *is* bumped, the outcome is CASE C: the archive is dropped
cleanly by design (`:1043-1055`). That is the acceptable behaviour and costs one
integer, so it belongs in the rename checklist even though the ids do not change
- `dock/state` embeds Qt object names built from tab ids
(`dock_manager.py:135 setObjectName("tab_" + ascii_slug(tab_id))`).

Recommendation: add a line to `docs/NAMING.md`: "window tab kinds and object
names are not part of the retired vocabulary; if any naming change touches them,
`LAYOUT_VERSION` must be incremented in the same commit."

### F8 - Shader/CPU boundary: one real symbol, not 25

Counting non-comment lines containing `cluster` across all seven
`atreeviewer/render/shaders/*.wgsl`:

```
background.wgsl 0   common.wgsl 1   debug.wgsl 0   mesh.wgsl 0
voxel.wgsl      0   voxel_compute.wgsl 0   voxel_resolve.wgsl 0
```

The single hit is `common.wgsl:75 cluster: i32`, a field of `struct DrawParams`.
No shader ever reads it (no `draw.cluster` anywhere), and wgpu binds by group and
index, not by name, so there is **no name pairing between WGSL and Python at all**
for this struct. The leader's "common 5 / voxel 6 / voxel_compute 14" are comment
lines.

What actually has to stay in sync is positional, not nominal:
`geometry.pack_draw_params` writes lane 21 (`:885`), lane 28 node,
lane 29 cluster (`:892-893`), and `common.wgsl:66-67` comments document lanes 20
and 21. Renaming the WGSL field is therefore safe; **reordering it is not**, and
the `space` comment at `:67` is documentation that F1 makes load-bearing.

Two places where shader names *are* referenced by name from Python, so a rename
there is caught rather than silent:

- `tests/test_render_channels.py:5709-5725` parses `struct Material` field names
and their trailing comments out of `common.wgsl` (`_MATERIAL_STRUCT`), then
`MaterialAbiPinTest.test_every_slot_lands_on_the_lane_and_component_named`
(`:5885`) and `test_the_shader_reads_exactly_the_claimed_lanes` (`:5916`) match
Python slot names against them. Not affected by this rename (material vocabulary),
but it is the precedent to cite if anyone wants a DrawParams pin.
- `tests/test_render_voxel.py:2018` asserts `int(view[21]) == 1` for an assembly
draw - the only test that guards the F1 lane, and it guards it only in the
`assembly` direction.

Recommendation: the shader files need comment edits only; put them in the last
commit of the series, and add a one-line pin in `pack_draw_params` that rejects
an unknown `space` value (fixes F1 cheaply, see F1).

### F9 - Places a word-boundary rename script will damage

`part*` token census in `atreeviewer/`: `apart` 37, `partly` 4, `partial` 2,
`partially` 2, `particular` 1, `partition` 1, `rpartition` 1, `party` 2,
`counterpart` 1 - 51 false positives against 130 real `part` hits, i.e. a
naive case-insensitive substring pass corrupts roughly one hit in four.
Concrete damage classes:

1. **Prose inside error and doc strings** (strings are user-visible through
`err`): `app.py:64` "no part of it inside this repository";
`cli/controller.py:2949,2982-2987` "that part answered for itself" (here
`part` means *code module*, not the retired term); `protocol.py:5`
"not part of the envelope"; `core/materials.py:119,185,678`;
`render/voxel_compute.py:179,244` "any part of it is nearer";
`ui/main_window.py:405` "is this panel part of the layout";
`ui/material_editor.py:312` "the part that differs".
`controller.py:2982` is the worst case: rewriting it makes the sentence about
lanes mean a domain object that no longer exists.
2. **Local variables named `part`/`parts` that mean list fragments**:
`cli/protocol.py:268-280` (`split_lines` token accumulator),
`core/materials.py:278` (`raw.replace(",", " ").split()`),
`render/geometry.py:963-966` (vector components written into the flat uniform
dict - renaming the local is harmless, renaming the `"%s.%d"` key is not),
`render/renderer.py:1325-1341` (`parts` is the frame-evidence key tuple),
`ui/hierarchy_outline.py:952-957` (bounds text) and `:985-991`
(`_material_tail`, which splits a **USD-style material name on `_`**),
`ui/status_text.py:143,221-234`, `tests/test_static_rules.py:357,451,483,625`.
`tools/_scan`/`harness.py:535-540` walks a dotted member path by `part` too, and
`harness.py:525` uses `member.partition(")==")`.
3. **Domain collisions that are not the retired term**: `SPACE_PART`,
`mesh_owner_part`, `owner_part`, `part_of_mesh_cluster`,
`instances["part_index"]` (file field), `core/container.py:538` "builder
padding is not part of the field", `render/device.py:94,222` "the discrete/integrated
part" (GPU selection), `render/background.py:21` "rotation part".

Safe boundary proposal for any script: operate on identifiers only, using a
Python tokenizer plus an explicit identifier allowlist, never on raw text.
Match `(?<![A-Za-z0-9_])(cluster|clusters)(?![A-Za-z0-9_])` and, for `part`,
match only the closed list
`{SPACE_PART, part_index, mesh_owner_part, owner_part, part_of_mesh_cluster,
_part_ids, parts}` plus the string literals the leader approves - and require a
manual pass for every occurrence of the bare word `part` in a string.

### F10 - `part` was not a synonym of representation, and v4 makes this worse

`docs/FORMAT.md:360-364` and `AssemblyTreeResources.h:73-78`: "A mesh cluster is
a whole part. Its positions are float32 in part space"; the builder still writes
"clusters part by part, each part's mesh then its voxel levels"
(`AssemblyTreeResources.h:162`). In the viewer, `part` named the *provenance
group* - which source part this geometry came from - while `representation`
names one drawable option of one node. `cli/controller.py:984-991` derives `part`
from `part_of_mesh_cluster(mesh)` or `instances["part_index"][instance]`, and
`ui/facade.py:2067` synthesises `nodes[node]["part"] = node`. These are
different questions; mapping both to `representation` erases the distinction and
leaves `node_row` with two same-named keys of different meaning
(`controller.py:1000-1002` currently emits `"part"`, `"mesh_cluster"`,
`"voxel_clusters"` side by side).

Compounding factor, out of scope for the naming decision but relevant to it: v4
removes `part_index` from `PackedInstance` (confirmed in the builder: `struct
PackedInstance` has only `transform[3][4]` and `maxScale`,
`AssemblyTreeResources.h:31-36`). So `model.py:342`,
`resource.py:809`, `controller.py:871,989` and `_fallback.py:1021` will have
nothing to read. Renaming a lookup that is about to return nothing to a word
that already means something else is the worst time to do it. Either keep a
`provenance`-style name for the group, or state in `docs/NAMING.md` that the
concept is deleted, not renamed.

### F11 - Name-driven meta gates: some flip silently

- `tests/test_static_rules.py:526-533` imports seven tables out of
`tests/test_cli_end_to_end.py` (`REQUIREMENT_MAP`, `REQUIRED_REQUIREMENTS`,
`UNMAPPED_COMMANDS`, ...) and `:455-458` maps a test id
`Class.test_method` to a file by string; `:482-489 _citation_is_live` checks that
a citation names a method that still exists. Renaming a test method that a prose
note cites changes the verdict of that gate rather than failing it loudly.
- `tests/selftest.py:250` pins `protocol` constants (`DEBUG_LAYERS`) and
`:260-266 PENDING_CAPABILITIES` probes `AtreeResource.cluster_summary` by dotted
path through `tests/harness.py:525-540`. A rename that misses the dotted string
reads as "member not exposed", i.e. the requirement row regresses from RESOLVED
to PENDING instead of erroring.
- `tests/test_static_checks.py:400` refuses hardcoded machine paths in
`.py/.wgsl/.toml/.txt`, and `:40` puts `.md` in `SOURCE_SUFFIXES` while
`:146 test_everything_is_ascii` runs `tools/check_ascii.py` over the whole
repository ("no source, shader, document or configuration file may hold a byte
above 0x7F", `tools/check_ascii.py:3-5`). **A `docs/NAMING.md` written in Chinese
would fail `test_everything_is_ascii` for every member's branch.** This is a hard
constraint on the contract document itself, not on the code.

### F12 - Docs and README are part of the external surface

`README.md` carries the grammar table (`:137`, `:146`), the frozen row shape
(`:230`), `cluster_summary` as a named accessor (`:234`), four literal reply
transcripts containing `"clusters"` / `"cluster_summary"` / `"cluster"`
(`:321`, `:327`, `:329`, `:498`), a requirement table row that mentions "mesh
clusters and voxel clusters" (`:382`), and measured perf tables whose column
header is `clusters` (`:1561`). `docs/CONTRACT.md` has 186 lines mentioning
`cluster`, including the two rulings that freeze the names (10.1, 10.2 quoted in
F3/F4). `docs/ARCHITECTURE.md` 15 lines, `docs/FORMAT.md` 46 lines - the latter
should mostly *not* change, because it describes the file (F1, F10).

If a rename leaves `README.md:321/327/329/498` stale, the documented protocol
sample becomes the only wrong description of a correct binary, and `tools/
visual_acceptance.py` reads its expectations from the live objects, so nothing
will tell you.

### F13 - Out-of-tree consumers

`tools/visual_acceptance.py` is a real consumer of the Python names, not a test:
`:2971-2996` reads `item["cluster"]`, `:3090-3143` chooses by cluster and asserts
`str(other.get("cluster")) in after["state_text"]`. It lives outside `tests/` so
a "rename the tests" pass will skip it. `tools/_nvab.py:185-199` and
`tools/_nvdata.py:65-102` are scratch probes over the same attributes.

---

## 2. Where I disagree with "rename everything, no compatibility"

The decision to keep no code path for the old words is fine and, per F4, is the
only shape the current gates can even express. I disagree with three specific
extensions of it:

1. **Do not rename the format mirror.** `core/container.py:40 ARRAY_NAMES`, the
dtype field names `nodes["mesh_cluster_index"]` and
`instances["part_index"]`, and `docs/FORMAT.md` are the file's vocabulary, set by
the builder (`AssemblyTreeResources.cpp:42-53`), not the viewer's. A viewer-side
`info` that calls array 4 `representations` no longer tells a user what the bytes
are, and it forks the two independent readers (`container.py` vs
`cli/_fallback.py`) that exist to cross-check each other. Draw the boundary at
`core/container.py` / `core/decode.py` field names.
2. **Do not rename the `space` enum values** (F1). They are load-bearing in four
implementations, one of them fails open, and the format document names the space
after the part.
3. **Do not treat `part` and `cluster` as one token.** `cluster` is a record id
that legitimately becomes "representation"; `part` is a provenance group and a
coordinate space that does not (F10). A table that maps both to
`representation` will need reverting.

Also worth flagging: 168 + 40 comment occurrences and 993 + 228 string-literal
occurrences mean most of this change is documentation volume, not behaviour.
Judged by risk, roughly 60 identifier sites (F2 table) plus the key sets in F5
are where the damage is; the rest is churn that a reviewer cannot meaningfully
check in one diff.

---

## 3. Answer to the specific question "what breaks for an external caller"

Ranked by how quietly it breaks:

1. `pick` / `describe` reply keys (`cluster` -> ...) and `node_summary` keys -
a script that reads `data["cluster"]` raises `KeyError`: loud, acceptable.
2. `debug cluster_bounds` - refused as an unknown layer: loud.
3. `info` array names - a script matching on `"clusters"` sees
`data.counts.clusters` vanish; `controller.py:859-861` only writes the key when
the lookup succeeded, so it can also disappear *silently* on the viewer side
(F2 last row).
4. Window layout: unchanged (F7).
5. Material presets, `.T3D` files, `.usd` files, `*_DynamicWind.json`, tracked
paths: **verified free of the retired vocabulary** -
`git ls-files | grep -iE 'cluster|part'` returns nothing, and
`grep -aoiE '(cluster|part)[a-z_]*' assets/yoshino_cherry_01/Material/*.T3D`
returns nothing. No data migration is needed anywhere outside the repository.

---

## 4. Suggested commit split

Ordered so each step leaves the suite interpretable. The point is not to keep
compatibility - it is to keep each failure attributable.

1. **Contract only** (`docs/NAMING.md` + `docs/CONTRACT.md` amendments +
`README.md` grammar/key tables). Adds no code change; ships the allowlist of
identifiers, the explicit exclusions from F1/F7/F10, and the ASCII rule.
2. **Core object names**: `RepresentationId.cluster`, `Geometry.cluster`,
`RenderItem.cluster` and the `core/resource.py` + `core/model.py` accessors.
Nothing external yet; the failures are `AttributeError`/`TypeError` at import
and in unit tests, which is the cheapest place to see 600 of them. Includes the
`docs/FORMAT.md`-facing exclusion list, so this commit also records what it did
*not* rename.
3. **Render layer + shaders comments**: `render/geometry.py` (incl.
`pack_draw_params(cluster=...)` and the `space` guard from F1), `render/voxel.py`,
`render/voxel_compute.py`, `render/renderer.py`, `render/channels.py`,
`render/debug_overlay.py`, then `common.wgsl:66-67,75` comments. Land the F1
unknown-value raise here, not in commit 1 - it is the only change that turns a
silent mis-transform into a build failure.
4. **Controller reply keys + facade probe lists + `cli/_fallback.py` together**.
These three must be one commit: the reply keys, the `CONTROLLER_FACADE_NAMES`
list, the `first_of` alias tuples and the fallback oracle are one duck-typed
contract (F3), and splitting them is exactly what produces the empty-menu
failure `CONTRACT.md:797` records.
5. **UI copy and the debug layer token**: badge text, tooltip line
`hierarchy_outline.py:402`, the six `DEBUG_LAYERS` names, the menu/HUD keys.
Re-archive `tools/pixel_baseline/02_hierarchy_outliner.png` (and
`03_selection_single_viewport.png`) in this commit via
`visual_acceptance --update-baseline`: the outliner baseline is a *compared*
entry (`tools/visual_acceptance.py:210-212`, tolerance `:218-231`), and its badge
and filter text change here. Note the badge already mixes vocabularies
(`"vox %d"` / `"mesh %d"` for the id, `"%d rep"` / `"rep ?"` for the count,
`hierarchy_outline.py:369-377`), so this commit needs a decision about the
count/id collision, not a mechanical rename.
6. **Test suite and tools**: `tests/*`, `tests/fixtures/*`,
`tools/visual_acceptance.py`, `tools/_nvab.py`, `tools/_nvdata.py`,
`tests/selftest.py` dotted probes and `test_static_rules.py` citations. Where a
test asserts error text, keep the assertion strings and the message in step -
13 `cluster_bounds` literals and the note-text assertions at
`test_render_debug.py:707,823` are text-equality, so they fail loudly.
7. **Optional, recommended**: bump `ui/dock_manager.py:87 LAYOUT_VERSION` and
delete the now-unused alias tuples (`facade.py:826`, `:2949`) once nothing
produces the old keys. This is the commit that closes the "no compatibility"
decision; before it, the code is renamed but still tolerant.

Commits 1-2 and 3-4 cannot be reordered; 5 and 6 can swap if a member needs the
pixel re-archive isolated. If the team prefers fewer commits, merge 2+3 and 4+5
- but never land a producer rename without its consumer strings in the same
commit, because F2/F3 say those seams are all `getattr`-guarded.

---

## 5. Verification limits and unresolved points

- I did not run the full test suite: with v3 fixtures it is expected red during
the v4 work (per the lead's own note), so a red baseline would not separate
naming damage from format damage. What I did run: the live CLI session in F5,
the QSettings replay in F7, `pack_draw_params` in F1, `facade._cluster_kind` /
`first_of` in F2, `tools/check_ascii.py` semantics by reading its rule. All on
`c04c55f`, root checkout, product code unmodified.
- `dock/version` read as `'5'` in CASE A, matching `LAYOUT_VERSION = 5`, so this
machine has a *current* archive that `restore()` accepts - the CASE B/C results
are the real behaviour, not a vacuous pass. The store was copied to an INI file
under the system temp dir; the registry was never written.
- The live archive listed 3 panel ids during the replay but 1 during the earlier
raw registry read, which means something re-persisted it in between - possibly
the user's own running session. This does not affect any conclusion (both
snapshots contain no retired vocabulary), but it is why I did not treat the
exact id list as evidence.
- Unverified: whether `docs/NAMING.md` will rename numpy dtype field names and
`ARRAY_NAMES`. If it does, F10 and F5 item 1 apply and the two independent
readers (`container.py`, `_fallback.py`) must be renamed identically or the
cross-check stops being independent - that is a design question for the lead, not
a defect.
- Unverified: the runtime cost of the F9 tokenizer-based sweep on `tests/` (I
counted with a tokenizer, but a rename *script* that uses it needs dev2's
allowlist first).
- Stale artifacts: `cache/selftest/png/overlay_cluster_bounds*.png` (126 files)
match the retired vocabulary by name, but `cache/` is gitignored (`.gitignore:4`)
and no live code writes those names anymore, so they are noise rather than a
baseline dependency. The committed baselines are the five PNGs under
`tools/pixel_baseline/`, none of which is named with the old vocabulary.
