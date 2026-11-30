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
In the tree merged at `36ccf45` all eight debt rows read RESOLVED and the blocked
table is empty, so that mechanism currently has nothing to say.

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

Contract 10.21 requires the map, not the claim. `tests/test_cli_end_to_end.py`
holds `REQUIREMENT_MAP`, one row per numbered requirement of the original brief, and
`RequirementMapTest` fails the build when a mapped verb disappears from
`cli/protocol.py`, when a row's cited test stops existing, when a row claims a verb
its own cited tests never send, or when the grammar grows a verb nobody maps. The
brief itself is not checked into this repository, so a row whose wording is only
backed by a contract ruling says `INFERRED` in the table below rather than pretending
to quote the brief: 10 of the 18 rows are tied to a ruling, 8 are dev4's narrowest
reading of the number against the API that answers it.

| req | what dev4 reads it to mean | CLI verbs | test that runs it |
|-----|-----------------------------|-----------|--------------------|
| 1 | window with docks that opens with no asset loaded | `tab` `layout` `stats` | `EnvelopeTest.test_state_only_commands_work_without_an_asset`, `GuiLinkageTest.test_offscreen_window_starts_loads_and_closes` |
| 2 | the container is read from disk and a rejected file states why | `load` `info` `nodes` | `RealAssetTest.test_header_counts_and_arrays`, `MalformedContainerTest.test_bad_magic`, `FallbackParityTest.test_the_fallback_never_replaces_the_default_reader` |
| 3.1 | nodes carry representations, mesh and voxel, in stored order | `nodes` `representations` `describe` | `RealAssetTest.test_representations_follow_the_stored_order`, `SyntheticSessionTest.test_full_chain` |
| 3.2 | one representation per node is picked, and the pick can change | `pick` `select` `unselect` | `SyntheticSessionTest.test_selection_and_representation_rules`, `SyntheticSessionTest.test_pick_defaults_to_the_selected_node` |
| 4.1 | the hierarchy is browsable outside the GUI | `nodes` `describe` `info` | `RealAssetTest.test_hierarchy_semantics`, `PristineSessionTest.test_describe_reports_null_for_an_unmeasured_metric` |
| 4.2 | selection draws, and an over large selection is stated and survived | `select` `render` `stats` | `RealAssetTest.test_selection_of_real_nodes_renders`, `test_cli_vram_pressure.TightBudgetPressureTest`, `test_cli_vram_pressure.FullSelectionPressureTest` |
| 4.3 | the background is the gradient, geometry is what leaves it | `render` | `PixelEvidenceTest.test_background_gradient_and_geometry` |
| 4.4 | frame cost is visible, rendering stops when static, no rate target | `stats` `render` `camera` | `SyntheticSessionTest.test_documented_acceptance_chain`, `ControllerBehaviourTest.test_frame_surface_reports_measured_numbers` |
| 4.5 | the full debug overlay set exists and each layer changes pixels | `debug` `render` `select` | `NewVerbTest.test_debug_layer_grammar`, `PixelEvidenceTest.test_debug_layers_change_pixels` |
| 5.1 | material maps are sampled into the drawn channels | `material` `channel` `render` | `NewVerbTest.test_material_maps_round_trip`, `PixelEvidenceTest.test_material_maps_sample_into_the_colour_channels` |
| 5.2 | the channel is switchable and both voxel backends show the same | `channel` `voxel_backend` `render` | `PixelEvidenceTest.test_channels_are_mutually_exclusive`, `PixelEvidenceTest.test_boxes_and_compute_silhouettes_agree` |
| 5.3 | vertex colour reads raw or semantic | `vertex_color` `channel` `render` | `NewVerbTest.test_vertex_color_modes`, `PixelEvidenceTest.test_vertex_color_modes_are_visible_on_screen` |
| 5.4 | alpha clip and double sided are user state, 0.333 by default | `material` `render` `select` | `NewVerbTest.test_material_double_sided_switch`, `PixelEvidenceTest.test_alpha_clip_discards_fragments` |
| 6 | one JSON object per line, documented grammar, error not traceback | `ping` `help` `quit` `load` `render` | `EnvelopeTest.test_ping_and_preload`, `GrammarErrorTest.test_each_error_path`, `ControllerBehaviourTest.test_command_surface_is_complete` |
| 7.1 | dependencies and asset paths are resolved and reported, not hardcoded | `info` `stats` | `PackageEntryTest.test_info_flag_reports_the_real_backends`, `PristineSessionTest.test_stats_reports_the_active_backends` |
| 7.2 | a large load stays responsive: parse in background, await it | `load_async` `wait` `info` `nodes` | `NewVerbTest.test_async_load_and_wait` |
| 8.1 | the self test drives the CLI for all functionality | `load` `select` `render` `stats` `help` | `PackageEntryTest.test_selftest_flag_forwards_arguments`, `SyntheticSessionTest.test_documented_acceptance_chain` |
| 8.2 | nothing is green that was not measured on a real asset | `info` `render` `stats` | `AssetGateTest.test_missing_shipped_assets_are_not_green`, `RealAssetTest.test_selection_of_real_nodes_renders`, `PixelEvidenceTest.test_the_gpu_report_reaches_the_cli` |

Three requirements are only partly answerable through the CLI and `REQUIREMENT_GAPS`
states how: `1` (the window object belongs to `ui`, the CLI carries the session and
tab state, the offscreen window suite covers the shell), `4.4` (stopping the loop on
an idle view is `ui` and `render` behaviour; the CLI reports measured frame cost and
never asserts a rate) and `7.1` (which Qt binding is chosen is decided by the GUI
process; the CLI reports what it resolved). No requirement in the map is gap free by
invention: a row that had no CLI surface at all would carry no command and a reason,
and today none needs that escape.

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
python -m tests.selftest [--suite NAME] [--budget 45] [--full] [--quick]
                         [--refresh] [--no-demo] [--quiet] [--list] [--assets-check]
                         [--json PATH]
```

One command runs everything: synthetic asset generation, the container format
suite, the cross process CLI suite, the static repository checks, the sibling
suites present in the checkout and the end to end JSON demo. Output is a per item
timing table, a per suite summary, the subsystem table (which member the default
path really uses), the contract members still owed by each owner and the blocked
assertion list, plus the total against the default 45 second budget of contract 10.8
(60 s hard cap, `--budget` raises only the guard).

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
offscreen Qt, with the four shipped assets present:

| invocation | items | wall clock |
|------------|-------|------------|
| `python -m tests.selftest` | 635 pass, 5 skip (0 blocked), 0 fail, 0 error | 37.91 s of the 45 s budget (36.61 s on a repeat of the same tree; 35.30 to 44.36 s across the runs recorded while writing this) |
| `python -m tests.selftest --quick` | 617 pass, 11 skip (0 blocked), 0 fail, 0 error | 32.03 s of the 45 s budget |
| `python -m tests.selftest --full --budget 120` | 640 pass, 0 skip (0 blocked), 0 fail, 0 error | 47.56 s of the 120 s budget |

Every dev4 suite is green and no self test row is blocked: no contract member this
run depends on is still owed. The five default skips are all tier gates, none is an
asset gap: `RealAssetTest.test_other_tiers_load` and
`TierSweepTest.test_every_shipped_tier_loads_and_frames_through_the_cli` (both
`--full`), and the three `--full` items in `test_cli_vram_pressure`,
`FullSelectionPressureTest` and both `UnboundedCacheControlTest` cases. Repeat runs of
the default invocation land
between 35 and 45 s, the sibling suites and the Qt children being the variable part,
and one dev3 timing assertion fails in roughly one run of four (Known
limitations). A run whose `ATREEVIEWER_ASSETS` points at an empty directory still
passes every row it can (`--suite static`: 23 pass, 0 fail, 3.12 s) and exits
**4**, naming the missing tiers and both ways forward, which is the negative case
`AssetGateTest` proves from the outside.

Per suite, from the default run above, against the contract 10.8 slices this branch
carries:

| suite | items | ms | slice |
|-------|-------|----|-------|
| `test_cli_end_to_end` (dev4) | 99 pass, 2 skip | 13459 | cli 13 s |
| `test_cli_vram_pressure` (dev4) | 7 pass, 3 skip | 1645 | cli 13 s |
| `test_format_synthetic` (dev4) | 31 pass | 100 | core 3 s |
| `test_static_checks` (dev4) | 18 pass | 2382 | static 2-3 s |
| `test_core_format` (dev1) | 121 pass | 2321 | core 3 s |
| `test_channels_synthetic` (dev1) | 27 pass | 127 | render 5 s |
| `test_render_channels` (dev2) | 64 pass | 1193 | render 5 s |
| `test_render_debug` (dev2) | 43 pass | 1074 | render 5 s |
| `test_render_voxel` (dev2) | 24 pass | 260 | render 5 s |
| `test_ui_app` (dev3) | 57 pass | 10676 | ui 15 s |
| `test_ui_docks` (dev3) | 139 pass | 3050 | ui 15 s |
| steps, the four assets and the JSON demo | 5 pass | 1468 | steps 3 s |

Against the 10.8 slices on this tree: render 2.65 of 5 s, ui 13.73 of 15 s, static 2.38
of 3 s, steps 1.47 of 3 s, core 2.42 of 3 s (dev1's `test_core_format` came back to
2.32 s here, under the figure the slice was cut against), and dev4's cli pair is 15.10 s
against 13,
which is the only slice over budget and is reported rather than absorbed by weakening a
test. Of that overage 1.65 s is the new pressure suite and about 0.7 s is the map guard
parsing the CLI sources; the rest is the same child process cost that was already the
largest single item when the slice was cut. Contract 10.8 says the owner trims setup and
child process cost, so the named candidates remain the four `test_cli_end_to_end`
child-process cases (1301 to 1758 ms each here: the two live GUI launches 3.47 s
together, one real asset selection 1.53 s, one debug layer grammar case 1.30 s) and the
eight frames of the pressure
suite, none of which can be dropped without losing a pixel or a process proof the
rulings ask for; merging the two GUI launches into one child that shows both `--present`
and a bounded `--exit-after` is the one ~1.7 s win available and it needs dev3 to agree
that one child may answer both questions. dev4 reports the measured
numbers rather than moving an assertion to chase a table, and the surplus is the pooled
child warming its first frames plus the live Qt and shipped asset children contract 5
and contract 9.4 now need. The suite
is pooled anyway: a fresh CLI child costs 0.25 s and its first frame 1.4 to 2.1 s.
Every GUI child sets `ATREEVIEWER_GUI_EXIT_AFTER_MS` and waits at most 15 s, which is
contract 10.7's rule against a hung subprocess. The exit codes, including the new `4`
for a run with no shipped asset evidence, are in the table above.

What `--full` actually adds, measured: five items and 9.65 s of suite time (37.91 s to
47.56 s), all of them real work rather than a repeat of a default assertion.
`test_other_tiers_load` decodes A, B and C in process and compares instance, node and
cluster counts;
`TierSweepTest` loads all four tiers through the live CLI session, cross checks `info`
against `nodes` and draws a 128 px frame on each (measured loads 56.9, 62.8, 17.2 and
9.1 ms for A, B, C and D over 1237, 843, 639 and 167 clusters, coverage 0.04327, 0.03687,
0.05994 and 0.05652);
`FullSelectionPressureTest` selects all 2361 nodes of tier A on the shipped 1 GiB cache
budget, which today ends in a stated refusal after 8.50 s at 1009.5 MiB live and 354
evictions, then proves the session still draws; `UnboundedCacheControlTest` is the
negative control in two parts, a cache with `ATREEVIEWER_GPU_CACHE_BYTES=-1` that grows to
5.2 MiB over 8 entries and retires nothing, and a repeat of the same unchanged selection
that is served from those entries (`geometry_cache_hits` 16 against 8 uploads). The name
therefore means "the expensive tiers", not "deeper assertions",
and the default run keeps every claim it makes provable in 45 s. `--quick` never reads
the shipped assets.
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
  354 evictions, 3.09 GB retired, 1009.5 MiB live over 67 entries), and the next frame
  after a clear draws 0.05232 coverage with the session alive. The bound limits the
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

