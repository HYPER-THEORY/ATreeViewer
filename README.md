# ATreeViewer

Viewer and tooling for baked Assembly Tree `.atree` assets: a 146 instance cherry
tree stored as a binary hierarchy of voxel clusters and triangle meshes, decoded
with numpy and drawn through wgpu.

This repository is built by four parallel worktrees against
[`docs/CONTRACT.md`](docs/CONTRACT.md), which is the binding interface
specification. `atreeviewer/cli`, `tests/harness.py`, `tests/selftest.py`,
`tests/fixtures`, `tools`, `pyproject.toml`, `requirements.txt` and this README
are owned by dev4. `atreeviewer/core` is dev1, `atreeviewer/render` is dev2,
`atreeviewer/ui` and `atreeviewer/app.py` are dev3.

## Status

Measured against the merged tree (contract sections 6, 9 and 10), not against a plan:

| layer | state |
|-------|-------|
| container format reader, CLI, test harness, synthetic asset generator | complete and self tested |
| `atreeviewer.core` resource model (dev1) | merged, `load` reads through `AtreeResource` |
| `atreeviewer.render` wgpu renderer (dev2) | merged, `render` draws on the GPU and reads the pixels back |
| `atreeviewer.ui` Qt widgets (dev3) | merged, the offscreen smoke test drives `MainWindow` |
| `atreeviewer/app.py` application shell (dev3) | merged, `python -m atreeviewer` opens the window and returns dev3's own exit code |

Nothing in the CLI imports a sibling module eagerly: `atreeviewer/cli/**` resolves
`atreeviewer.core.resource`, `atreeviewer.core.camera`, `atreeviewer.render.channels`
and `atreeviewer.render.renderer` at call time and reports what it found in
`stats.backends`. The bundled reader and the CPU stub stay behind
`--fallback-reader` and `--stub-renderer` and never replace the default path
(`tests/test_cli_end_to_end.py` proves both directions).

Contract members other suites still owe this branch are probed live and printed by
the self test; the CLI refuses to fake them and blocks the affected assertion with
an owner and a section number instead of loosening it. Since contract 10.9 the block
text is assembled from that same probe and names the renderer or table that is
actually bound in the session, and `tests/test_static_checks.py` fails the build when
a blocked reason is literal only or when the debt table disagrees with the probe.
In the tree merged at `2dae815` all eight debt rows read RESOLVED and the blocked
table is empty, so that mechanism currently has nothing to say.

Requirement 1 through 8 have a row each in the coverage map under `Commands` below,
and `tests/test_static_rules.py` fails the run when a row loses its verb, its test,
its acceptance frame or its stated reason. The delivered run is the default
invocation of `tests/selftest.py`; `--quick` and `--full` are the same suite with
cases removed or added, and the summary prints which cases the run being reported
did not measure.

## Install

Python 3.10 or newer. Development runs on 3.13; `tools/check_py310.py` keeps every
file valid on 3.10.

```
pip install -r requirements.txt        # exact measured versions
pip install -e ".[gui]"                # plus PySide6, wgpu, rendercanvas
```

The headless path only needs `numpy`, `Pillow` and `lz4`. Compressed containers
(flags bit 0, which includes every shipped asset) need `lz4`. If the package is
not installed, `atreeviewer/_deps.py` and the CLI reader fall back to an unpacked
wheel found in `ATREEVIEWER_PYDEPS` or in the first `<ancestor>/cache/pydeps`
directory, so a plain checkout works without installing anything. Never install
into the system interpreter without asking first.

## Run

```
python -m atreeviewer                      # the GUI shell (dev3), --load/--width/--height pass through
python -m atreeviewer --exit-after 3000    # GUI only: the live window closes by itself after 3 s
python -m atreeviewer --info               # which backend each layer resolves to
python -m atreeviewer --cli --json-stdio   # the CLI facade, one JSON reply per line
python -m atreeviewer --cli --info         # same facade, one command from argv
python -m atreeviewer.cli --load assets/yoshino_cherry_01/Tree_Yoshino_Cherry_01_D.atree \
    --json-stdio
python -m atreeviewer.cli --command "load path/to/tree.atree" --command info
python -m tests.selftest                   # the whole self test, about 35 seconds
```

Paths may be quoted (`load "C:/some path/tree.atree"`) and several commands may
share one line separated by `;`. Backslashes are never treated as escapes, so
Windows paths need no doubling. Exit status: `0` every command succeeded, `1` at
least one reply was `ok:false`, `2` the session could not start (unreadable input,
bad argument), `3` the self test time budget was exceeded or the GUI shell is
missing. The GUI branch returns `atreeviewer.app.main`'s own code, so dev3's `3`
(no controller) and `4` (no renderer) pass through unchanged.

What the GUI branch forwards is exactly `atreeviewer/__main__.gui_argv`: `--load PATH`
when it was typed, `--width`/`--height` always, and `--exit-after MS` only when it was
typed. The width and height flags carry argparse defaults, so a bare
`python -m atreeviewer` explicitly sends `--width 1280 --height 800`; those are dev3's
own `DEFAULT_WIDTH` and `DEFAULT_HEIGHT`, so the window that opens is the one dev3 would
have built anyway. `--exit-after` is the automated launch switch of contract 10.7: dev3
owns the window and clamps the delay to `atreeviewer.app.AUTO_EXIT_MAX_MS` (5000 ms),
so a longer request still closes on its own. dev3's own suites drive the same behaviour
through `ATREEVIEWER_GUI_EXIT_AFTER_MS`, which does not need the entry point.

### Reply envelope

Exactly one JSON object per line, ASCII, key order fixed:

```
{"ok": true, "cmd": "info", "data": {...}, "ms": 1.42, "err": ""}
```

`ok` is a bool, `cmd` echoes the command name, `data` is an object, `ms` is the
measured duration of that command, `err` is a one line ASCII message. `ok:false`
always carries a non empty `err`, diagnostics go to stderr and never into stdout.

### Commands

| command | arguments | result |
|---------|-----------|--------|
| `ping` |  | liveness check, returns the process time |
| `load` | `<path>` | parse an .atree file and reset the session |
| `load_async` | `<path>` | start a background parse, readiness is reported by info and wait |
| `wait` | `[timeout_s]` | block until a pending async load finishes |
| `info` |  | container header and array table of the loaded asset |
| `describe` | `[node] [representation]` | asset detail, node summary and cluster summary |
| `nodes` | `[limit]` | node list with children, instance and representation count |
| `representations` | `<node>` | representations of one node, coarse voxel to mesh |
| `select` | `<node...>` | replace the selection, no argument clears it |
| `unselect` | `<node...>` | remove nodes from the selection |
| `pick` | `[node] [index-or-label]` | choose the representation drawn for a node, no argument restores the default one |
| `channel` | `[name]` | read or set the visualization channel |
| `vertex_color` | `<raw\|semantic>` | how the vertex color channel is interpreted |
| `voxel_backend` | `<boxes\|compute>` | how voxel clusters are drawn |
| `debug` | `<layer\|all\|none> [on\|off]` | toggle a debug overlay layer |
| `camera` | `fit\|orbit <dx> <dy>\|pan <dx> <dy>\|zoom <delta>` | drive the orbit camera |
| `render` | `<width> <height> [png_path]` | draw one frame offscreen and measure the pixels |
| `material` | `list \| show <i> \| <i> map <bc\|normal> <path> \| <i> clear_map <bc\|normal> \| <i> alpha_clip <value> \| <i> double_sided <on\|off>` | material editing |
| `tab` | `new <hierarchy\|viewport\|material> [title] \| list \| hide <index> \| show <index>` | tab model |
| `layout` | `<tabs\|split_h\|split_v\|grid>` | dock layout mode |
| `stats` |  | session counters, timings and active backends |
| `help` | `[command]` | grammar summary |
| `quit` |  | leave the REPL |

Channels are `shade`, `vertex_normal`, `vertex_tangent`, `vertex_color`, `uv0`
to `uv3`, `base_color`, `detailed_normal`. `channel` without an argument reports
which of them the loaded asset can actually feed, so a missing tangent stream
never renders as a silent black. The two material channels follow the **live
material table**, not the file header: `base_color` is available only while some
material has a base colour map assigned and `detailed_normal` only while some
material has a normal map, and both drop out again when the map is cleared with
`material <i> clear_map <bc|normal>`. `channel base_color` on a resource with no
map is refused with

```
channel 'base_color' is not available: no material has a base color map assigned, set one with 'material <i> map bc <path>' (available: shade vertex_normal uv0)
```

and the same sentence, without the fix hint, is the `reason` on that channel's row
of the `catalog` in every `channel` reply, while `available` stays the list you may
actually switch to. A channel whose map is assigned but whose file has since
disappeared remains available and degrades to a constant colour (contract section 5),
which is a different case from an unassigned map.

A material table that cannot be built is an error, not a degradation. `load` answers
`ok: false` with `building the material table failed (<Exception>: <detail>), so
materials cannot be used; the resource names ...`, and the resource is not adopted at
all, so no half configured session is left behind. The same holds when the renderer
refuses the table for a frame: the reply says `the renderer refused the material table
(...)`, and neither a frame nor a png is reported. Only a file that went missing after
it was assigned stays silent, because that table itself is fine.
`vertex_color` picks `raw` or `semantic`
(`rgb*(0.6, 0.6, 0.15)` with blue carrying the stored alpha), `voxel_backend`
picks `boxes` or `compute` and `debug` toggles the six overlay layers named in
contract section 9.2. Every one of them answers `applied: false` when the active
renderer cannot honour the request instead of pretending it did, and each reply
carries the evidence for that answer: `pending` says the request is stored until
the next frame, `renderer` names the class the session is bound to and `wired`
says whether `set_debug_source` and `set_debug_selection` were fed (contract 10.3,
an overlay with no source draws nothing). `material list` adds `table_class`, so a
refusal always says which object was probed.

`default_representation` answers with exactly the seven keys contract 10.1 freezes,
`node, cluster, kind, label, lod_error, is_voxel, space`, and `pick` reports those
plus `changed` and `selected`. They are plain dicts on every path: dev1's
`RepresentationId` never crosses the controller boundary, because both the JSON
protocol and the UI consume dicts. `describe` forwards `node_summary` and
`cluster_summary` from `AtreeResource`, so the reporting fields follow dev1's key
set instead of a remembered list.

`render` measures the frame it drew: the reply carries the RGBA block statistics
(coverage, per row endpoints of the `#bdc3c7` to `#2c3e50` background gradient,
foreground histogram) so a black or empty draw fails rather than passing. The
first frame in a process also pays the adapter and shader set-up, about 1.4 s.
The histogram step packs each quantized RGB triple into one `int64`
(`(r << 32) | (g << 16) | b`) and takes the unique rows in one dimension, because
`numpy.unique(axis=0, return_counts=True)` on that buffer was the only step over
100 ms in a frame: profiled at 152.51 ms inside a live session, and 35.6 ms isolated
best of repeats on a 1024 x 1024 readback. The packed form measures 0.60 ms there,
0.04 ms on a 256 x 256 frame, and takes the whole `_frame_stats` call from 150.91 ms
to 78.00 ms cold on asset D. Keys, counts and the top eight colours are unchanged;
ties among equally frequent colours are now broken by ascending packed value rather
than by an unstable sort, which makes the reported order reproducible.
The same path backs the facade methods `atreeviewer/ui/facade.py` probes
(`render_to_target`, `last_frame_ms`), which attach a target, draw and detach it
again, and report `attached` and `draws` with the measured pixels.

A complete session, with the real replies from this checkout (data truncated):

```
$ python -m atreeviewer.cli --json-stdio
load cache/selftest/synth/default_lz4.atree
{"ok": true, "cmd": "load", "data": {"backend": "core", "channels": ["shade", ...], "nodes": 5, "clusters": 9, ...}, "ms": 8.99, "err": ""}
select 0 1
{"ok": true, "cmd": "select", "data": {"added": [0, 1], "count": 2, "selected": [0, 1]}, "ms": 0.02, "err": ""}
describe 0
{"ok": true, "cmd": "describe", "data": {"cluster": 7, "cluster_summary": {"kind": "voxel", "lod_error": 1.0, "voxels": 67, ...}, "node_summary": {"node": 0, "voxel_levels": 1, "representation_labels": [...], "default_representation": {"node": 0, "cluster": 7, "kind": "voxel", "label": "node 0 voxel LOD 0 (1.0000)", "lod_error": 1.0, "is_voxel": true}, "space": "assembly", ...}, ...}, "ms": 0.22, "err": ""}
pick
{"ok": true, "cmd": "pick", "data": {"changed": false, "cluster": 8, "kind": "voxel", "label": "node 1 voxel LOD 0 (0.8000)", "lod_error": 0.8, "node": 1, "selected": [0, 1], "space": "assembly"}, "ms": 0.06, "err": ""}
channel
{"ok": true, "cmd": "channel", "data": {"all": ["shade", ...], "available": ["shade", ...], "catalog": [{"available": true, "code": 0, "name": "shade", "reason": "", ...}], "channel": "shade", "debug_layers": ["bvh_box", ...], "exclusive": true, "vertex_color_modes": ["raw", "semantic"], "voxel_backends": ["boxes", "compute"]}, "ms": 0.78, "err": ""}
render 48 48 frame.png
{"ok": true, "cmd": "render", "data": {"backend": "wgpu", "channel": "shade", "gpu_ms": 77.518, "ms": 77.54, "pixels": {"coverage": 0.10981, "signature": "09417ea9b60a3262", ...}, "renderer": "ViewerRenderer", "voxel_backend": "boxes", ...}, "ms": 2128.04, "err": ""}
vertex_color semantic
{"ok": true, "cmd": "vertex_color", "data": {"applied": true, "pending": false, "renderer": "ViewerRenderer", "semantic_encoding": "rgb*(0.6,0.6,0.15), blue=stored alpha", "vertex_color": "semantic"}, "ms": 0.24, "err": ""}
voxel_backend compute
{"ok": true, "cmd": "voxel_backend", "data": {"applied": true, "default": "boxes", "offered": ["boxes", "compute"], "pending": false, "renderer": "ViewerRenderer", "voxel_backend": "compute"}, "ms": 21.31, "err": ""}
debug all on
{"ok": true, "cmd": "debug", "data": {"applied": true, "enabled": true, "layers": {"bvh_box": {"applied": true, ...}, ...}, "pending": false, "renderer": "ViewerRenderer", "state": {"bvh_box": true, ...}, "target": "all", "wired": {"selection": true, "source": true}}, "ms": 0.09, "err": ""}
stats
{"ok": true, "cmd": "stats", "data": {"backends": {"camera": "atreeviewer.core.camera", "channels": "atreeviewer.render.channels", "materials": "core", "renderer": "wgpu", "resource": "core", ...}, "metrics": {"frames": 1, "last_frame_ms": 77.518, "voxel_backend": "compute", ...}, ...}, "ms": 0.12, "err": ""}
quit
{"ok": true, "cmd": "quit", "data": {"bye": true}, "ms": 0.0, "err": ""}
```

### Requirement coverage map

Contract 10.21 requires the map, not the claim. `tests/test_cli_end_to_end.py` holds the
rows (`REQUIREMENT_MAP`, `REQUIREMENT_FRAMES`, `REQUIREMENT_GAPS`,
`ACCEPTANCE_IN_FLIGHT`) and `tests/test_static_rules.py` enforces them, so a mapped verb
that disappears from `cli/protocol.py`, a cited test that stops existing, a row that
claims a verb its own cited tests never send, a frame id
`tools/visual_acceptance.py` does not write, a grammar verb nobody maps, or a README row
that drifts from the data fails the build. The table below is generated from that data.

The delivered run is the default tier: `python tests/selftest.py` inside the 45 s budget
is the number this repository reports green, `--quick` is the same suite with the shipped
assets taken away and `--full` is the same suite with the extra asset tier added back, and
the summary prints exactly which cases the default excludes and what each of them costs.
`status` says `proven` only where a live test and a real frame agree today. `in flight`
means the frame depends on a change another developer still owes, and `no frame` means the
requirement has no picture to point at and says why below.

The brief itself is not checked into this repository, so a row whose wording is only backed
by a contract ruling says `INFERRED` in its `basis` field rather than pretending to quote
the brief: 10 of the 18 rows are tied to a ruling, 8 are dev4's narrowest reading of the
number against the API that answers it.

| req | what dev4 reads it to mean | CLI verbs | test that runs it | visual_acceptance frame | status |
|-----|------------------------------|-----------|--------------------|--------------------------|--------|
| 1 | the tool is an application window with docks that opens with no asset loaded | `tab` `layout` `stats` `render` | `EnvelopeTest.test_state_only_commands_work_without_an_asset`, `test_cli_empty_session.EmptySessionWireTest.test_the_wire_refuses_data_verbs_and_answers_frame_verbs`, `test_cli_empty_session.EmptySessionFrameTest.test_the_png_is_the_gradient_row_by_row`, `GuiLinkageTest.test_offscreen_window_starts_loads_and_closes` | `01_empty_window` `01_empty_viewport` | in flight |
| 2 | the .atree container is read from disk: header, array table, lz4 framing, and a rejected file states why | `load` `info` `nodes` | `RealAssetTest.test_header_counts_and_arrays`, `EnvelopeTest.test_replies_are_single_line_json`, `MalformedContainerTest.test_bad_magic`, `FallbackParityTest.test_the_fallback_never_replaces_the_default_reader` | `02_loaded_window` `02_viewport_after_load` | proven |
| 3.1 | geometry is a node tree whose leaves carry representations, mesh clusters and voxel clusters, in the stored order | `nodes` `representations` `describe` | `RealAssetTest.test_hierarchy_semantics`, `RealAssetTest.test_representations_follow_the_stored_order`, `RealAssetTest.test_selection_of_real_nodes_renders`, `SyntheticSessionTest.test_full_chain` | `02_hierarchy_tab` | proven |
| 3.2 | exactly one representation per node is chosen for drawing, and the choice can be changed and cleared | `pick` `select` `unselect` | `SyntheticSessionTest.test_selection_and_representation_rules`, `SyntheticSessionTest.test_pick_defaults_to_the_selected_node` | `04_representation_list` `04_representation_switched` | proven |
| 4.1 | the hierarchy is browsable outside the GUI: counts, bounds, instances and per node detail | `nodes` `describe` `info` | `RealAssetTest.test_hierarchy_semantics`, `SyntheticSessionTest.test_full_chain`, `PristineSessionTest.test_describe_reports_null_for_an_unmeasured_metric` | `02_hierarchy_tab` `02b_selected_node_keeps_its_name` | proven |
| 4.2 | selecting nodes draws them, and a selection that overflows device memory is stated and survived, not crashed | `select` `render` `stats` | `RealAssetTest.test_selection_of_real_nodes_renders`, `test_cli_vram_pressure.TightBudgetPressureTest.test_crossing_the_budget_evicts_and_reports_it`, `test_cli_vram_pressure.TightBudgetPressureTest.test_the_session_still_answers_after_the_pressure`, `test_cli_vram_pressure.FullSelectionPressureTest.test_selecting_every_node_states_its_limit_and_the_session_recovers`, `test_cli_vram_pressure.FullSelectionEvictionTest.test_every_node_of_the_asset_evicts_and_the_scene_still_clears_to_the_gradient`, `test_cli_vram_pressure.EvictionChurnSurvivalTest.test_rotating_selections_under_a_256_kib_ceiling_keep_the_child_alive` | `03_selection_single` `03_selection_multi` | proven |
| 4.3 | the viewport background is the gradient from #bdc3c7 to #2c3e50 and geometry is what leaves it | `render` | `PixelEvidenceTest.test_background_gradient_and_geometry`, `test_cli_empty_session.EmptySessionFrameTest.test_the_png_is_the_gradient_row_by_row`, `test_cli_empty_session.EmptySessionWireTest.test_the_wire_png_is_the_gradient`, `test_cli_vram_pressure.TightBudgetPressureTest.test_the_session_still_answers_after_the_pressure` | `01_empty_viewport` | in flight |
| 4.4 | frame cost is visible to the user and rendering stops when the view is static; no minimum frame rate is set | `stats` `render` `camera` | `SyntheticSessionTest.test_documented_acceptance_chain`, `ControllerBehaviourTest.test_frame_surface_reports_measured_numbers`, `ControllerBehaviourTest.test_camera_state_is_composed_from_public_attributes` | `05_default_channel_hud` `08_idle_stopped` | proven |
| 4.5 | the full debug overlay set exists and every layer changes the drawn frame | `debug` `render` `select` | `NewVerbTest.test_debug_layer_grammar`, `PixelEvidenceTest.test_debug_layers_change_pixels` | no frame (reason below) | no frame |
| 5.1 | material map sampling reaches the drawn channels, so a bound base colour or normal map changes pixels | `material` `channel` `render` | `NewVerbTest.test_material_maps_round_trip`, `PixelEvidenceTest.test_material_maps_sample_into_the_colour_channels` | `09_material_editor` `09_materials_window` | proven |
| 5.2 | the visualization channel is switchable, availability follows the asset, and both voxel backends show the same set | `channel` `voxel_backend` `render` | `SyntheticSessionTest.test_channel_availability_follows_the_asset`, `PixelEvidenceTest.test_channels_are_mutually_exclusive`, `PixelEvidenceTest.test_boxes_and_compute_silhouettes_agree` | `06_channel_*` | proven |
| 5.3 | the vertex colour channel can be read raw or as a semantic id | `vertex_color` `channel` `render` | `NewVerbTest.test_vertex_color_modes`, `PixelEvidenceTest.test_vertex_color_modes_are_visible_on_screen` | `06_channel_vertex_color` | proven |
| 5.4 | alpha clip and double sided are user state, 0.333 by default, and 0.0 is a value rather than a sentinel | `material` `render` `select` | `NewVerbTest.test_material_double_sided_switch`, `PixelEvidenceTest.test_alpha_clip_discards_fragments` | `09_material_editor` | proven |
| 6 | one JSON object per line over stdin and stdout, a documented grammar, and an error reply instead of a traceback | `ping` `help` `quit` `load` `render` | `EnvelopeTest.test_ping_and_preload`, `EnvelopeTest.test_replies_are_single_line_json`, `NewVerbTest.test_grammar_lists_the_new_verbs`, `GrammarErrorTest.test_each_error_path`, `ControllerBehaviourTest.test_command_surface_is_complete` | no frame (reason below) | no frame |
| 7.1 | dependencies, bindings and the asset directory are resolved at run time and reported, never hardcoded | `info` `stats` | `PackageEntryTest.test_info_flag_reports_the_real_backends`, `EnvelopeTest.test_replies_are_single_line_json`, `PristineSessionTest.test_stats_reports_the_active_backends` | no frame (reason below) | no frame |
| 7.2 | large loads stay responsive: an asset can be parsed in the background and awaited without losing the session | `load_async` `wait` `info` `nodes` | `NewVerbTest.test_async_load_and_wait` | `02_loaded_window` | proven |
| 8.1 | the self test drives the CLI interface for all functionality | `load` `select` `render` `stats` `help` | `PackageEntryTest.test_selftest_flag_forwards_arguments`, `NewVerbTest.test_grammar_lists_the_new_verbs`, `SyntheticSessionTest.test_documented_acceptance_chain`, `ControllerBehaviourTest.test_command_surface_is_complete` | no frame (reason below) | no frame |
| 8.2 | nothing is reported green that was not measured on the real asset, and an absent asset is loud | `info` `render` `stats` | `AssetGateTest.test_missing_shipped_assets_are_not_green`, `RealAssetTest.test_container_truth_table`, `RealAssetTest.test_selection_of_real_nodes_renders`, `EnvelopeTest.test_replies_are_single_line_json`, `PixelEvidenceTest.test_the_gpu_report_reaches_the_cli` | `11_saved_render_image` | proven |

Three requirements are only partly answerable through the CLI, and `REQUIREMENT_GAPS`
carries the reason for each, verbatim:

* `1` - the window itself is a ui object; the CLI carries the session and tab state and the offscreen window suite covers the shell
* `4.4` - stopping the render loop on an idle view is a ui and render behaviour; the CLI reports measured frame cost and never asserts a frame rate
* `7.1` - Qt binding selection is decided by the ui process; the CLI reports which bindings and backend it resolved

Four rows have no acceptance frame of their own. Ruling 10.21 asks for a human reason
instead of silence, so `REQUIREMENT_FRAMES` holds one for each and this is that text
verbatim:

* `4.5` - the debug overlay has no acceptance step of its own on main: step_channels and step_materials never toggle a layer, so the overlay is proven by tests/test_render_debug.RealAssetOverlayTest pixel diffs and by the CLI debug verb instead
* `6` - the JSON protocol is a pipe with no window, so there is nothing to photograph; the envelope is proven by EnvelopeTest and by the documented demo chain in tests/selftest.py
* `7.1` - which Qt binding won is process state the tool reports in its manifest rather than a frame; the window frames above only exist because the resolved binding drew them
* `8.1` - requirement 8.1 is about the self test itself: its frames are every other row of this table, and its own proof is the suite output plus SyntheticSessionTest.test_documented_acceptance_chain

Two rows are in flight and are therefore not counted as proven:

* `1` - dev3, contract 10.20: the CLI half landed in phase 8, where test_cli_empty_session.EmptySessionWireTest.test_the_wire_refuses_data_verbs_and_answers_frame_verbs draws 1280x800 from a session with no asset across the real --json-stdio boundary and EmptySessionFrameTest.test_the_png_is_the_gradient_row_by_row measures that png row by row; what is still owed is the ui half -- no ui test names the gradient the live window presents, and tools/visual_acceptance.py has to write 01_empty_viewport from a presented frame
* `4.3` - dev3, contract 10.20: the gradient behind an empty draw list is proven render-side by EmptyViewportFrameTest.test_the_frame_after_the_last_geometry_is_pure_gradient in tests/test_render_channels.py and, since phase 8, CLI-side by EmptySessionFrameTest.test_the_ui_door_returns_the_same_frame_as_the_verb, which shows the facade method the viewport tab calls answers the same frame the render verb does, plus PixelEvidenceTest.test_background_gradient_and_geometry; the ui side that shows it in the live window is being fixed on dev/3

`stats` also carries the geometry cache block that requirement 4.2 is asserted on:
`geometry_uploads`, `geometry_cache_hits`, `geometry_cache_stale`,
`geometry_evictions`, `geometry_evicted_bytes`, `geometry_cache_entries`,
`geometry_live_bytes` and `geometry_max_bytes`. `geometry_max_bytes` is the byte
ceiling in force (1 GiB by default, `ATREEVIEWER_GPU_CACHE_BYTES` to change it, `-1`
meaning unbounded), and it is `null` before the first frame because the cache object
is created by the renderer on the first upload and contract 9.5 forbids a friendly
zero where nothing was measured.

### Waiting for a background load

`load` blocks until the container is parsed. A driver that has to keep a window
responsive (or a test that must not exceed a launch budget) uses the async pair and
polls, all of it inside the same one JSON reply per line protocol:

```
$ python -m atreeviewer.cli --json-stdio
load_async cache/selftest/synth/default_lz4.atree
{"ok": true, "cmd": "load_async", "data": {"backend": "core", "path": "C:/.../default_lz4.atree", "pending": true, "state": "running", "thread": "atreeviewer-load"}, "ms": 6.02, "err": ""}
stats
{"ok": true, "cmd": "stats", "data": {"loaded": "", "pending_load": {"error": "", "path": "cache/selftest/synth/default_lz4.atree", "running": true, "state": "running"}, ...}, "ms": 0.07, "err": ""}
wait 2
{"ok": true, "cmd": "wait", "data": {"backend": "core", "pending": false, "state": "ready", "waited_ms": 8.3, "nodes": 5, "clusters": 9, "channels": ["shade", "vertex_normal", "vertex_tangent", "vertex_color", "uv0", "uv1", "uv2", "uv3"], ...}, "ms": 8.35, "err": ""}
stats
{"ok": true, "cmd": "stats", "data": {"loaded": "C:/.../default_lz4.atree", "pending_load": null, ...}, "ms": 0.07, "err": ""}
```

The recipe, in words:

- `load_async <path>` never waits. Its `data` is `{pending: true, path, backend, state:
  "running", thread}` and the reply `ms` is the time it took to *start* the parse, not to
  finish it. A second `load_async` while one is running is refused with
  `an async load of <path> is still running, run 'wait' first`, and any dependent command
  (`render`, `describe`, `stats` reaching for the resource) with
  `the async load of <path> is still running, run 'wait' first`.
- Poll with either `stats` (non blocking: `data.pending_load` is `null` once the resource
  is adopted, otherwise `{path, state, error, running}`) or `wait <timeout_s>` (blocks up
  to that many seconds and then returns the same payload `load` would have returned, with
  `pending: false`, `state: "ready"` and the measured `waited_ms`).
- Poll every **25 ms**. That is what the harness waits with
  (`tests/harness.py`, `wait_idle`) and what the GUI readiness timer uses
  (`atreeviewer/ui/main_window.py`, `LOAD_AWAIT_MS`), so a poll loop that is good for one
  of them is good for all three. Polling faster only buys latency nobody measures, and a
  slower interval pushes the total against the launch budget.
- When the budget runs out the reply is a plain error, not a silent timeout:
  `ok: false` with
  `err: "the async load of <path> is still running after <timeout_s> s"`, or
  `err: "async load failed: <Exception>: <message>"` if the parse itself threw. Both
  count the session's `errors` in `stats`, and the pending record stays readable through
  `stats.pending_load`, so a driver can decide between waiting longer and giving up.
- The GUI forwards the same rules: `--width` and `--height` are forwarded to the window
  unconditionally (no `default=None`, because the window defaults live in the ui layer and
  the entry point must not duplicate them), while `--exit-after MS` is forwarded **only
  when it was given**, so an interactive launch never picks up an auto exit.

## Self test

```
python -m tests.selftest [--suite NAME] [--budget SECONDS] [--full] [--quick]
                         [--refresh] [--no-demo] [--quiet] [--list] [--assets-check]
                         [--json PATH]
```

One command runs everything: synthetic asset generation, the container format
suite, the cross process CLI suite, the static repository checks, the sibling
suites present in the checkout and the end to end JSON demo. Output is a per item
timing table, a per suite summary, the subsystem table (which member the default
path really uses), the contract members still owed by each owner and the blocked
assertion list, plus the total against the default 45 second budget of contract 10.8
(60 s hard cap, `--budget` raises only the guard) and the tier block that says which cases
this run did not measure. `--full` asks for a 120 s guard of its own by default, because it
runs cases the delivered tier leaves out rather than the same cases slower.

Exit codes:

| code | meaning |
|------|---------|
| 0 | green, and the shipped assets were really read |
| 1 | an item failed or errored |
| 2 | the harness or the command line broke |
| 3 | the wall clock budget was exceeded |
| 4 | no shipped asset evidence: a tier is missing, or an item that reads one was skipped |

Code 4 exists because a run that never opened a real asset proves far less than one
that did, and the CLI degrades to a synthetic-only tier when `assets/yoshino_cherry_01`
is not checked out: without this rule that run reported green. The gate reads two
things, both from this very run: whether tiers A, B, C and D are on disk under the
resolved assets directory, and whether any item was skipped with a note saying an
asset was absent or suppressed. The assertions that go away are the real asset ones:
`RealAssetTest` (channel availability, tier counts, stats, materials, pixels),
`FallbackParityTest` (oracle parity on a real container), `GuiLinkageTest` (the
offscreen window over asset D and its 1024 px frame), `test_render_debug`'s
`RealAssetOverlayTest` and `test_ui_app`'s `TestRealAssetLaunch`. `--quick` (or
`ATREEVIEWER_SKIP_ASSETS=1`) is the only way to accept their absence and still be
green, and the run says so out loud. `--assets-check` prints just that verdict and
returns its code, which is what the negative test in
`tests/test_cli_end_to_end.AssetGateTest` drives with an empty `ATREEVIEWER_ASSETS`.

Exit code 4 is a belt-and-braces gate rather than the ordinary symptom of a missing
asset: `AssetGateTest.test_missing_shipped_assets_are_not_green` reaches it by running
`python tests/selftest.py --assets-check` against an empty `ATREEVIEWER_ASSETS`,
because in a normal full run the asset assertions fail or error first and the run
exits 1, so nobody sees 4 unless the suites are green and the evidence is what is
missing.

Measured on CPython 3.13.11, an NVIDIA RTX 4060 Laptop GPU through Vulkan and
offscreen Qt, with the four shipped assets present. **The delivered run is the default
invocation**: that is the number contract 10.16 signs off on, and the other two tiers are
the same suite with cases removed or added, never the same cases run weaker.

| invocation | items | wall clock |
|------------|-------|------------|
| `python -m tests.selftest` (delivered) | 670 pass, 7 skip (0 blocked), 0 fail, 0 error | 37.71 s recorded, of the 45 s budget; six runs measured 37.35 to 40.61 s |
| `python -m tests.selftest --quick` | 652 pass, 13 skip (0 blocked), 0 fail, 0 error | 33.55 s recorded, of the 45 s budget; four runs measured 33.20 to 34.78 s. Exit 0 only because the missing asset evidence is stated |
| `python -m tests.selftest --full` | 677 pass, 0 skip (0 blocked), 0 fail, 0 error | 54.57 s recorded, of the 120 s budget; three runs measured 54.01 to 54.57 s |

`--full` now carries its own 120 s guard by default (`FULL_BUDGET_S` in
`tests/selftest.py`, `--budget` still overrides): the delivered run is what contract 10.8
budgets at 45 s, and asking the wider tier to fit the narrower tier's clock would only
produce a run that stops half way. A run that does stop at its budget exits **3** and
refuses to record its tier, because a prefix of a tier is not that tier:

```
  tiers: quick not recorded, this run stopped at the 6s budget, so its case list is a prefix of the tier rather than the tier
    raise the guard with --budget 66 or run the narrower tier
```

The summary itself prints the three tier numbers and the distance between them, case by
case, from `cache/selftest/tier_ledger.json`: every unfiltered run that finishes records
its own measured seconds per case, and the `tiers` block lists which cases this run did not
measure together with the seconds the other tier spends on them. A case no recorded run has
measured prints as `unmeasured`, never as zero (contract 9.5). On the tree above, from one
ledger written by the runs in that order:

* `--full` over the delivered run: **7 extra cases, 15.34 s of case time, 16.86 s of wall
  clock**, which is the line the delivered run itself prints. The seven, with the seconds the
  recorded full run measured, are
  `RealAssetTest.test_other_tiers_load` 0.13 s, `TierSweepTest` 0.17 s (all four tiers loaded
  and framed through one live CLI session), and five `test_cli_vram_pressure` cases:
  `FullSelectionPressureTest` 9.02 s, `EvictionChurnSurvivalTest` 2.46 s,
  `FullSelectionEvictionTest` 2.46 s, and both `UnboundedCacheControlTest` cases (1.10 s and a
  0.00 s assertion). The three full runs of this tree summed the same seven to 15.3 to 15.6 s,
  so the printed gap moves by a third of a second, not by a class. `--full` adds coverage, it
  does not deepen an assertion: no default case gets a weaker body when `--full` is off.
* the delivered run over `--quick`: **18 extra cases and 3.79 s of case time** for the current
  ledger pair (33.55 s quick against 37.71 s delivered, so 4.16 s of wall clock; the pair
  measured one run earlier printed 3.78 s and 3.80 s, and other pairs on this tree have printed
  4.00 s and 6.34 s, because wall clock also carries the Qt
  children). The 18 are all the shipped asset tier: `RealAssetTest`, `FallbackParityTest`, the
  `GuiLinkageTest` window and `TightBudgetPressureTest`. That is what exit code 4 is for. The
  `--quick` run's own block lists the 13 cases it skipped and what each costs in the default
  tier: 5 of them are real default-tier cases worth 1.66 s, and the other 8 are `--full` cases the
  default tier skips too, so they print as `no recorded default run measures it either` instead
  of being handed seconds.

Every dev4 suite is green and no self test row is blocked: no contract member this run
depends on is still owed. The seven default skips are all tier gates, none is an asset gap
or a sibling's debt. Six runs of the default invocation taken for this page measured
37.35, 37.71, 39.37, 39.54, 40.24 and 40.61 s (39.14 s mean) against the 45 s guard; the
sibling suites and the Qt children are
the variable part, and one dev3 timing assertion
fails in roughly one run of four (Known limitations). A run whose `ATREEVIEWER_ASSETS`
points at an empty directory still passes every row it can (`--suite static`: 43 rules
across `test_static_checks` and `test_static_rules`, 48 rows with the five step rows, 0 fail)
and exits **4**, naming the missing tiers and both ways forward, which is the
negative case `AssetGateTest` proves from the outside.

Per suite, from the 37.71 s delivered run the tier block above prints as `this run`, against
the contract 10.8 slices this branch carries:

| suite | items | ms | slice |
|-------|-------|----|-------|
| `test_cli_end_to_end` (dev4) | 92 pass, 2 skip | 12724 | cli 13 s |
| `test_cli_vram_pressure` (dev4) | 7 pass, 5 skip | 1479 | cli 13 s |
| `test_static_rules` (dev4) | 25 pass | 198 | static 3 s |
| `test_static_checks` (dev4) | 18 pass | 1795 | static 3 s |
| `test_format_synthetic` (dev4) | 31 pass | 74 | core 3 s |
| `test_core_format` (dev1) | 121 pass | 2123 | core 3 s |
| `test_material_columns` (dev1) | 9 pass | 1304 | not in the 10.8 list |
| `test_channels_synthetic` (dev1) | 27 pass | 124 | render 5 s |
| `test_render_channels` (dev2) | 67 pass | 1242 | render 5 s |
| `test_render_debug` (dev2) | 43 pass | 1224 | render 5 s |
| `test_render_voxel` (dev2) | 29 pass | 267 | render 5 s |
| `test_ui_app` (dev3) | 57 pass | 10767 | ui 15 s |
| `test_ui_docks` (dev3) | 139 pass | 2802 | ui 15 s |
| steps, the four assets and the JSON demo | 5 pass | 1429 | steps 3 s |

Against the 10.8 slices on this tree, using that section's own grouping: core 2.20 of 3 s
(`test_core_format` 2123 plus `test_format_synthetic` 74), render 2.86 of 5 s, ui 13.57 of 15 s,
static 1.99 of 3 s, steps 1.43 of 3 s, and dev4's cli pair 14.20 s against 13. The
`test_material_columns` suite dev1 added carries 1.30 s that the 10.8 list has no line for, so
the real core spend is 3.50 s against a 3 s figure once it is charged there. The cli pair is
the one slice the contract does name that is over its own figure, and the over-run is 1.0 to
2.6 s rather than noise: six delivered runs measured the pair at 13.98, 14.20, 14.50, 14.75,
14.78 and 15.60 s (14.64 s mean), and the whole run at 37.35, 37.71, 39.37, 39.54, 40.24 and
40.61 s (39.14 s mean). Three facts explain it.
Main (`2dae815`) measured the cli tier at 11.768 s with `test_cli_end_to_end` alone. Since then
dev4 added `test_cli_vram_pressure` (1.48 to 1.59 s for its 7 default cases) and the CLI answers
the requirements the map needs, which took `test_cli_end_to_end` from 11.77 s to 12.49, 12.72
and 14.07 s.

Contract 10.8 says the owner trims setup and child process cost rather than assertions, so
the candidates are named and measured. Two of them are outside dev4's files:

* `GuiLinkageTest.test_present_application_shell_starts_and_closes` (1.70 s) and
  `GuiLinkageTest.test_exit_after_bounds_the_live_shell` (1.68 s) each launch a real Qt
  child. Merging them into one child that answers both questions saves about 1.7 s and needs
  dev3 to agree one process may carry two proofs;
* `RealAssetTest.test_selection_of_real_nodes_renders` (1.47 s) is the first case to select
  shipped asset nodes in a live child, and it is the row 4.2 evidence.

What dev4 already did for the clock is move the requirement map guard out of the cli tier
into `test_static_rules`, which took the pair from 15.10 s (the round before the move) to
13.71 s in that round's measurement; on this tree the six runs land between 13.98 and
15.60 s, because the pressure suite is now part of the pair and the machine is slower under
the Qt suites. The static tier pays 0.19 to 0.26 s for
25 rules instead of the 0.7 s of cli time the guard used to cost, because the guard parses
each source once and walks each function body instead of reparsing it per assertion. dev4
asks the owner of contract 10.8 for one of two rulings, since the arithmetic cannot be
settled inside the branch's own files: raise the cli slice to 16 s (the delivered run still
finishes, 37.71 s in the recorded run and 37.35 to 40.61 s across six), or list
`test_cli_vram_pressure` as its own 2 s line and keep cli at 13 s for `test_cli_end_to_end`,
whose own measured range on this tree is 12.49 to 14.07 s and 12.72 s in the recorded run, so
the pressure suite's 1.48 s is what carries the pair over the 13 s figure. The
suite is pooled anyway: a fresh CLI child costs 0.25 s and
its first frame 1.4 to 2.1 s. Every GUI child sets `ATREEVIEWER_GUI_EXIT_AFTER_MS` and waits
at most 15 s, which is contract 10.7's rule against a hung subprocess. The exit codes,
including the `4` for a run with no shipped asset evidence and the `3` for a run that stops
at its guard, are in the table above.

What `--full` buys, item by item, with the seconds it measured (the same seven rows and
seconds the delivered run's `tiers` block prints as the cases it does not measure):
`test_other_tiers_load` decodes A, B and C in process and compares instance, node and
cluster counts (0.13 s);
`TierSweepTest` loads all four tiers through the live CLI session, cross checks `info`
against `nodes` and draws a 128 px frame on each (0.17 s; measured loads 59.8, 58.0, 15.6
and 11.8 ms for A, B, C and D over 1237, 843, 639 and 167 clusters, coverage 0.04327,
0.03687, 0.05994 and 0.05652);
`FullSelectionPressureTest` selects all 2361 nodes of tier A on the shipped 1 GiB cache
budget, which today ends in a stated refusal after 8.36 s at 1009.5 MiB live and 354
evictions, then proves the session still draws (9.02 s); `FullSelectionEvictionTest` selects
all 291 nodes of tier D under a 2 MiB ceiling and asserts the eviction counters and the
gradient after the clear (2.46 s, 291 uploads, 290 evictions, 900.5 MiB retired, the pressuring
frame covering 0.07092);
`EvictionChurnSurvivalTest` rotates 24 node windows over
12 frames under a 256 KiB ceiling (2.46 s, 287 evictions and 911.5 MiB retired in that run,
no refusal, the child exiting 0); `UnboundedCacheControlTest` is the negative control in two parts, a
cache with `ATREEVIEWER_GPU_CACHE_BYTES=-1` that grows to 5.2 MiB over 8 entries and retires
nothing, and a repeat of the same unchanged selection that is served from those entries
(`geometry_cache_hits` 16 against 8 uploads), together 1.10 s. The name therefore means "the
expensive tiers", not "deeper assertions", and the delivered default run keeps every claim it
makes provable inside its guard: the select-all eviction case stays in `--full` because its
2.46 s would take dev4's cli pair from 14.20 s to 16.66 s against a 13 s allocation, and the
default tier keeps `TightBudgetPressureTest`, which asserts the same three things (nonzero
`geometry_evictions` and `geometry_evicted_bytes`, a correct frame, and the gradient after the
selection is cleared) over 8 nodes at a 4 MiB ceiling and accounts for 1.18 s of the
pressure suite's 1.54 s in that run. `--quick` never reads the
shipped assets.
Suites are plain `unittest`, pytest is not used anywhere
(`tests/test_static_checks.py` fails the build if it comes back).

A missing GPU driver or adapter is a failure, never a skip: `harness.require_gpu`
raises and the pixel suites report that the machine cannot produce the evidence.
An assertion that needs a contract member another owner has not landed keeps its
full body and raises `unittest.SkipTest` through `harness.skip_blocked`, which
names the owner, the contract section and the state the probe of this very run
found, in the blocked table.

Individual suites and the standalone rules:

```
python -m unittest tests.test_cli_end_to_end -v
QT_QPA_PLATFORM=offscreen python -m unittest -v \
    tests.test_cli_end_to_end.GuiLinkageTest      # the live offscreen window suite
python -m tests.selftest --suite format --quiet
python tools/check_ascii.py
python tools/check_py310.py
```

## Synthetic assets

`tests/fixtures/synth_atree.py` is a byte exact writer for the format described
in contract section 2, `tests/fixtures/synth_assets.py` builds the ready made
cases. The generator covers what the shipped assets do not: three materials,
tangents, vertex colors, four UV sets, a multi level part voxel chain, assembly
space BVH proxies, anisotropic and non unit instance transforms, multi segment
material ranges, non trivial uv bias and scale, brick masks that cross the 19 bit
sign boundary and all 64 blockMax combinations. Output is a few kilobytes and
every file is read back and verified by the writer itself.

| asset | bytes | instances | nodes | clusters | bricks | voxels | verts | tris | ranges | materials | uv sets | tangents | colors |
|-------|-------|-----------|-------|----------|--------|--------|-------|------|--------|-----------|---------|----------|--------|
| `default_raw` | 8016 | 3 | 5 | 9 | 15 | 171 | 12 | 16 | 20 | 3 | 4 | yes | yes |
| `default_lz4` | 6654 | 3 | 5 | 9 | 15 | 171 | 12 | 16 | 20 | 3 | 4 | yes | yes |
| `torture_raw` | 7532 | 2 | 3 | 4 | 73 | 201 | 4 | 4 | 63 | 2 | 2 | yes | no |
| `torture_lz4` | 5693 | 2 | 3 | 4 | 73 | 201 | 4 | 4 | 63 | 2 | 2 | yes | no |

`torture_*` carries one brick per blockMax combination, `default_*` carries the
wider attribute matrix. Both are cross read by `tests/test_format_synthetic.py`
against `atreeviewer/cli/_fallback.py`. That file is a test only reference oracle for
the format, not a shipping code path: its own docstring says so, the CLI reaches it
only when `atreeviewer.core` cannot be imported at all, and `stats` reports the live
backend either way. It duplicates dev1's `ARRAY_NAMES` and element sizes on purpose,
and `tests/test_cli_end_to_end.FallbackParityTest` compares the two readers on a real
container down to the values, not the shapes: every element of all twelve arrays, the
brick origin, blockMax, count, occupancy mask and voxel offsets of sampled bricks, the
decoded material name blob, and one voxel cluster decoded into positions, indices,
per brick materials, sizes and lod error (normals and colours within one stored byte).

## Repository rules that tests enforce

* every text file is pure ASCII, checked byte by byte (`tools/check_ascii.py`);
* every module parses on Python 3.10 and avoids 3.11 plus library entries
  (`tools/check_py310.py`);
* `from __future__ import annotations` in every module;
* Qt is imported only in the files enumerated by `QT_ALLOWED_FILES` in
  `tests/test_static_checks.py`: the `atreeviewer/ui/` modules, `atreeviewer/app.py`,
  `tests/test_ui_*`, and `tools/visual_acceptance.py`, whose entry carries its purpose
  (it opens a real desktop window to screenshot the renderer, so Qt there is the tool
  doing its job). The whitelist is per file, every entry must state a use, and
  `atreeviewer/cli`, `atreeviewer/core` and `atreeviewer/render` are scanned so a new
  import there fails the run (`test_qt_only_in_ui_layer`);
* `atreeviewer/**` may not import anything under `tools/**`, and the self test may not
  launch `tools/visual_acceptance.py`. Those two rules keep the acceptance tool an
  outside observer instead of a dependency of the product or of the green run
  (`test_the_product_does_not_reach_the_tools_directory`,
  `test_the_selftest_does_not_launch_the_visual_acceptance_tool`);
* test code may not import pytest, the harness is `unittest` (`test_no_pytest`);
* `.wgsl` sources live under `atreeviewer/render/shaders` (`test_shaders_live_in_render`);
* no absolute machine path is written into any delivered file;
* the repository root holds only the five files allowed by contract section 1.

Two rules exist because a merged branch broke them (contract 10.5 and 10.9):

* a contract member another owner owes is probed by identity, never by truthiness
  (`harness.resolve_member`), so a frozen dataclass field defaulting to `0.0`,
  `False` or `""` counts as present, and the debt table the self test prints has to
  agree with that live probe (`MemberProbeTest.test_the_pending_table_matches_the_probe`);
* every `BLOCKED` skip reason interpolates a value the same function just probed, so
  it names the renderer or table that is really bound and cannot survive a merge as a
  remembered sentence (`test_blocked_skips_quote_a_live_probe`);
* `CliProcess.send` answers with the `ok/cmd/data/ms/err` envelope, so a test may
  index only those five keys off the value it returns. Every payload field
  (`applied`, `readback`, `wired`, `items`, `pixels`) is reached through
  `harness.assert_ok` or `self.ok`, which fail with the reply's own `err` text when
  the command refused instead of raising a `KeyError` about a key that only exists
  inside `data`. The rule is machine checked now
  (`test_cli_replies_are_read_at_their_own_level`): every name a test binds to a
  `send()` result is collected per function, and subscripting it with anything but
  one of the five envelope keys fails the static suite, which reuses the single
  parsed tree of each module so the extra pass costs about 0.3 s.

`tests/test_static_rules.py` is a second static suite: it reads the requirement map,
the CLI grammar, the acceptance tool and this README with `ast` and text, and never
imports a test module, starts a child process or opens a GPU, so it runs in all
three tiers for 0.18 s. Half of it enforces contract 10.21 (every numbered
requirement keeps a row, no verb is left outside the map, every cited test and frame
is live, every gap states a human reason instead of silence, and this README mirrors
the map row for row); the other half enforces the ownership half of 10.21 (only
`cli/protocol.py` defines a requirement universe, the frozen member copies may not
grow, and the material and degraded-LOD answers are read from their owners).

## Known limitations

Nothing in the CLI is waiting on a sibling any more: the debt table the self test
prints reads RESOLVED for all eight contract members, and the blocked table is
empty. `material <i> double_sided <on|off>` now asserts the accepted write end to
end (`applied`, `readback is True`, the `material list` row going `True` then
`False`, and a frame that still draws at least 0.002 coverage), which is the test
that used to be a blocked refusal. `python -m atreeviewer --exit-after MS` is landed
now, so the blocked row that named it is gone and the default self test reports zero
blocked assertions. What is left is outside files dev4 owns.

* `tests/test_ui_app.py` (owner dev3) has one timing-sensitive assertion that fails
  intermittently *inside* the default self test and passes standalone:
  `TestAsyncLoad.test_a_real_asset_loads_without_the_ui_thread_waiting_for_it`. Its own
  evidence line explains the mechanism: it ticks a 10 ms `QTimer` across the decode and
  requires `window_ms // 10 - 2` callbacks to land while the load is still running, so a
  93 ms window must deliver 7 of at most 9 ticks. Two of the eight default runs taken for
  this page failed exactly there (`FAIL 598.4` with "window 93.4 ms, 6 ticks inside
  (expected ~9), 3 after" and `FAIL 473.8` with "window 91.6 ms, 6 ticks inside"), while
  `python -m tests.selftest --suite test_ui_app` passed four runs out of four in 11.3 to
  11.6 s. The dropped ticks are GIL scheduling while the controller's decode thread runs,
  and the number of chances to drop one grows with the window, so a fixed tolerance of two
  cannot hold at every decode time. dev4 does not edit this file; the numbers are for dev3.
* The same live window logs `render failed: RuntimeError: controller offers no render
  path` a couple of times before the load reports ready (visible in the status log the
  offscreen smoke test prints). The frame that follows succeeds, so the wording is a
  dev3 diagnostic problem, not a draw failure: `atreeviewer/ui/viewport_tab.py` builds
  that message from `facade_value`, which swallows the exception `require_resource()`
  raises before an asset exists and reports the last route as "no render path". Recorded
  here for dev3; dev4 owns neither file.
* Everything contract 10 froze on the render side has landed and is measured rather
  than skipped: `set_voxel_backend`, `set_debug_layers` with its source and
  selection, `attach_target` and `detach_target`, and the iterable `MaterialTable`
  inversion. The boxes and compute silhouettes agree, each of the six overlay layers
  changes the frame, and `render_to_target` reports measured coverage, so none of
  those verbs is grammar-only coverage any more.
* Selecting every node of tier A (2361 nodes over 1237 clusters) is still refused by the
  device, now as a stated error instead of a dead process: `select` of all 2361 nodes
  answers in 0.03 s, `render 256 256` answers
  `geometry upload failed for cluster 42: GPUValidationError: ... Not enough
  memory left.` after 8.5 s, `stats` shows the shipped 1 GiB budget engaged (421 uploads,
  354 evictions, 3.09 GB retired, 1009.5 MiB live over 67 entries), and after the refusal the
  session clears, selects 3 nodes and draws a real frame again at 0.05232 coverage with the
  child alive. The bound limits the
  *cache*, not the allocations still in flight: the driver runs out at the moment the
  cache is legally sitting on its ceiling, having already retired three times that much,
  so eviction alone does not return the memory. For
  dev2, with numbers: `tests/test_cli_vram_pressure.FullSelectionPressureTest`.
* Byte budget and cross frame reuse interact in a way only dev2 can settle, so the probe
  states both halves as measured facts. With `ATREEVIEWER_GPU_CACHE_BYTES=-1` a repeated
  8 node selection of tier D is served from the cache: `geometry_cache_hits` goes 0, 8,
  16 over three frames while `geometry_uploads` stays at 8 and `geometry_live_bytes`
  holds at 5.2 MiB. Under a 4 MiB ceiling the same selection reports `geometry_cache_hits`
  0 and creates all 8 entries again every frame, although roughly six entries are resident
  at the end of each frame. Reuse appears to stop entirely once eviction starts instead of
  degrading to the resident subset. The pressure suite therefore asserts growth, bounds and
  survival under pressure and reuse only where the budget cannot interfere, so a future fix
  is not pinned to today's behaviour.
* Under a deliberately tight ceiling, eviction itself never kills the session: no route
  found so far produces exit 127 or a traceback on stderr. `select` of every node of a
  real asset at a 2 MiB budget answers, `stats` reports nonzero `geometry_evictions` and
  `geometry_evicted_bytes` (2 MiB against 25.9 GB of tier A geometry retires constantly),
  and the frames before and after are correct. The recorded `--full` run measured it
  directly: all 291 nodes of tier D under a 2 MiB ceiling drew 0.07092 of the frame with
  291 uploads, 290 evictions and 900.5 MiB retired, and the frame after the clear is the
  gradient (`FullSelectionEvictionTest`, 2.46 s). The churn control rotates 24 node windows
  over 12 frames under a 256 KiB ceiling and retired 287 entries and 911.5 MiB without a
  single refusal, the child exiting 0 (`EvictionChurnSurvivalTest`, 2.46 s). Both are
  `--full` cases; the delivered default tier keeps `TightBudgetPressureTest`, which asserts
  the same three properties (nonzero `geometry_evictions` and `geometry_evicted_bytes`, a
  frame that really drew, and the gradient after the selection is cleared) over 8 nodes at a
  4 MiB ceiling. The remaining bound is
  dev2's: the cache cannot retire the entry the current frame is drawing, so a single
  cluster larger than the ceiling stays resident until the frame ends, which the same run
  printed as `1 entries / 4.2 MiB live` against a 2 MiB ceiling.

