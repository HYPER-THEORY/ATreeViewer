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
In the tree this page measures (main `1f3fb27`, the contract 10.8 re-cut plus the 10.21
ratification and the 10.22 and 10.23 rulings, with the dev4 phase 8 commits merged on top) all
eight debt
rows read RESOLVED and the blocked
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
python -m tests.selftest                   # the whole self test, 44.99 s against a 45 s guard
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
| `render` | `<width> <height> [png_path]` | draw one frame offscreen and measure the pixels; answers with nothing loaded, and the frame is the background gradient |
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
first frame in a process also pays the adapter and shader set-up. Re-probed on the final tree with
`--json-stdio` children, that first `render` command measures 1.95 s at 96x64 and 2.14 to 3.08 s at
1280x800 with a cold driver cache, and the same command measured 1.13 to 1.15 s in the earlier
probes of this round taken back to back, when the driver had already built the pipeline: the size
barely matters, the device state does. Each frame after it costs 0.06 to 0.08 s at 1280x800 (the
draw itself 0.25 to 0.29 ms) and about 0.002 s at 96x64.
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

Contract 10.22 is the ruling that makes an empty session a state rather than an error, on top of
the 10.20 ownership split, and this is the only place the CLI distinguishes a session with an asset
from one without; the split is by verb, not by convenience. `render` answers with nothing loaded and
draws the gradient at the size you asked for; on a fresh `--json-stdio` session `render 1280 800
empty.png` returns `ok: true` with `"asset": null`, `"items": 0`, `"format": "1280x800x4"` and a
`pixels` block whose top row is (189, 195, 199) and bottom row (44, 62, 80), which is what
`test_cli_empty_session.EmptySessionWireTest` reads back off the wire. The facade method the
viewport tab calls, `render_to_target`, answers the same frame and is not a REPL verb, so the
REPL still answers `unknown command 'render_to_target'` exactly as it did before; the pair is
`FRAME_VERBS` in the controller, and `EmptySessionFrameTest` proves both doors return the same
signature. The thirteen data verbs (`camera`, `channel`, `debug`, `describe`, `info`, `material`,
`nodes`, `pick`, `representations`, `select`, `unselect`, `vertex_color`, `voxel_backend`, which
is exactly `HeadlessController.REQUIRES_ASSET`) keep the refusal word for word, `no asset loaded,
run 'load <path>' first`, and a frame asked while the *first* decode is still running refuses with
`a load is still running, run 'wait' first`. No wgpu device exists until a frame is asked for: an
empty REPL session opens in 0.17 s and stays at zero devices however many verbs it answers, which
`EmptySessionPostureTest` checks against the device cache, and on a machine that cannot enumerate
an adapter both frame doors answer one line naming the cause (`no wgpu device (a missing driver or
adapter is a failure, not a skip): RuntimeError: ...`) with no traceback, no png and no renderer,
which the same class proves by replacing `atreeviewer.render.device.get_device` with a refuser.

The empty session, from this checkout over the same transport, with nothing loaded. Verbatim except
that the `debug_layers` map, a few trailing keys and the png directory are elided the way the block
below elides them:

```
$ python -m atreeviewer.cli --json-stdio
stats
{"ok": true, "cmd": "stats", "data": {"backends": {"resource": "none", "camera": "none", "renderer": "wgpu", "channels": "atreeviewer.render.channels", "materials": "core", "python": "3.13.11"}, "loaded": "", "tabs": 0, "selected": [], "loads": 0, "renders": 0, "errors": 0, "metrics": {"frames": null, "last_frame_ms": null, "adapter": null, "geometry_uploads": null, ...}, "session_s": 0.006, ...}, "ms": 5.5088, "err": ""}
render 1280 800 empty.png
{"ok": true, "cmd": "render", "data": {"width": 1280, "height": 800, "renderer": "ViewerRenderer", "backend": "wgpu", "asset": null, "items": 0, "gpu_ms": 71.11, "ms": 71.155, "channel": "shade", "vertices": 0, "indices": 0, "geometry_notes": [], "pixels": {"width": 1280, "height": 800, "coverage": 0.0, "covered_pixels": 0, "signature": "47358a2c5d48486d", "foreground_signature": "da39a3ee5e6b4b0d", "foreground_histogram": {}, "top_row_rgb": [189, 195, 199], "bottom_row_rgb": [44, 62, 80], "background_top": [189, 195, 199], "background_bottom": [44, 62, 80], "max_background_deviation": 0, "background_rows": 800, "mean_rgb": [116, 128, 139], "format": "1280x800x4", "source": "renderer"}, "png": ".../empty.png"}, "ms": 3090.5592, "err": ""}
describe 0
{"ok": false, "cmd": "describe", "data": {}, "ms": 0.0099, "err": "no asset loaded, run 'load <path>' first"}
nodes 2
{"ok": false, "cmd": "nodes", "data": {}, "ms": 0.0042, "err": "no asset loaded, run 'load <path>' first"}
quit
{"ok": true, "cmd": "quit", "data": {"bye": true}, "ms": 0.0064, "err": ""}
```

`stats` proves the posture from the other side: the session answers with `resource: none`, zero
loads and `frames: null`, and no device has been touched. The `render` line is the first frame the
process ever draws, so its 3090 ms envelope is the cold device and renderer while the draw itself is
the 71 ms inside `data`. `47358a2c5d48486d` is the frame signature the suite pins row by row,
`da39a3ee5e6b4b0d` is `sha1(b"")[:16]`, the hash of no foreground pixel at all, and
`max_background_deviation: 0` says every one of the 800 rows sits exactly on the contract ramp.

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

Contract 10.21 requires the map, not the claim, and its phase 8 ratification requires a
frame column and a tier column beside every row. `tests/test_cli_end_to_end.py` holds the
rows (`REQUIREMENT_MAP`, `REQUIREMENT_FRAMES`, `REQUIREMENT_TIERS`, `REQUIREMENT_GAPS`,
`ACCEPTANCE_IN_FLIGHT`) and `tests/test_static_rules.py` enforces them, so a mapped verb
that disappears from `cli/protocol.py`, a cited test that stops existing, a row that
claims a verb its own cited tests never send, a frame id
`tools/visual_acceptance.py` does not write, a tier claim that disagrees with the skip
decorator on the case it describes, a row that cites no case running in the delivered
tier, a grammar verb nobody maps, or a README row
that drifts from the data fails the build. The table below is generated from that data.

The delivered run is the default tier: `python tests/selftest.py` inside the 45 s budget
is the number this repository reports green, `--quick` is the same suite with the shipped
assets taken away and `--full` is the same suite with the extra asset tier added back, and
the summary prints exactly which cases the default excludes and what each of them costs.
`tier` names the run this row's proof needs: `delivered` means every case the row cites
runs inside the delivered self test, and a row that also leans on cases only `--full` runs
says so with their count instead of reading as covered. Ruling 10.23 is why that cell is
data: the guard reads the decorators off the cited cases, so a tier claim nobody fed to a
gate cannot survive a run.
`status` says `proven` only where a live test and a real frame agree today. `in flight`
means the frame depends on a change another developer still owes, and `no frame` means the
requirement has no picture to point at and says why below.

The brief itself is not checked into this repository, so a row whose wording is only backed
by a contract ruling says `INFERRED` in its `basis` field rather than pretending to quote
the brief: 10 of the 18 rows are tied to a ruling, 8 are dev4's narrowest reading of the
number against the API that answers it.

| req | what dev4 reads it to mean | CLI verbs | test that runs it | tier | visual_acceptance frame | status |
|-----|------------------------------|-----------|--------------------|-----------------------|--------------------------|--------|
| 1 | the tool is an application window with docks that opens with no asset loaded | `tab` `layout` `stats` `render` | `test_cli_empty_session.EmptySessionWireTest.test_the_wire_answers_state_verbs_and_keeps_the_envelope`, `test_cli_empty_session.EmptySessionWireTest.test_the_wire_refuses_data_verbs_and_answers_frame_verbs`, `test_cli_empty_session.EmptySessionFrameTest.test_the_png_is_the_gradient_row_by_row`, `GuiLinkageTest.test_offscreen_window_starts_loads_and_closes` | delivered | `01_empty_window` `01_empty_viewport` | in flight |
| 2 | the .atree container is read from disk: header, array table, lz4 framing, and a rejected file states why | `load` `info` `nodes` | `RealAssetTest.test_header_counts_and_arrays`, `test_cli_empty_session.EmptySessionWireTest.test_the_wire_answers_state_verbs_and_keeps_the_envelope`, `MalformedContainerTest.test_bad_magic`, `FallbackParityTest.test_the_fallback_never_replaces_the_default_reader` | delivered | `02_loaded_window` `02_viewport_after_load` | proven |
| 3.1 | geometry is a node tree whose leaves carry representations, mesh clusters and voxel clusters, in the stored order | `nodes` `representations` `describe` | `RealAssetTest.test_hierarchy_semantics`, `RealAssetTest.test_representations_follow_the_stored_order`, `RealAssetTest.test_selection_of_real_nodes_renders`, `SyntheticSessionTest.test_full_chain` | delivered | `02_hierarchy_tab` | proven |
| 3.2 | exactly one representation per node is chosen for drawing, and the choice can be changed and cleared | `pick` `select` `unselect` | `SyntheticSessionTest.test_selection_and_representation_rules`, `SyntheticSessionTest.test_pick_defaults_to_the_selected_node` | delivered | `04_representation_list` `04_representation_switched` | proven |
| 4.1 | the hierarchy is browsable outside the GUI: counts, bounds, instances and per node detail | `nodes` `describe` `info` | `RealAssetTest.test_hierarchy_semantics`, `SyntheticSessionTest.test_full_chain`, `PristineSessionTest.test_describe_reports_null_for_an_unmeasured_metric` | delivered | `02_hierarchy_tab` `02b_selected_node_keeps_its_name` | proven |
| 4.2 | selecting nodes draws them, and a selection that overflows device memory is stated and survived, not crashed | `select` `render` `stats` | `RealAssetTest.test_selection_of_real_nodes_renders`, `test_cli_vram_pressure.TightBudgetPressureTest.test_crossing_the_budget_evicts_and_reports_it`, `test_cli_vram_pressure.TightBudgetPressureTest.test_the_session_still_answers_after_the_pressure`, `test_cli_vram_pressure.FullSelectionPressureTest.test_selecting_every_node_states_its_limit_and_the_session_recovers`, `test_cli_vram_pressure.FullSelectionEvictionTest.test_every_node_of_the_asset_evicts_and_the_scene_still_clears_to_the_gradient`, `test_cli_vram_pressure.EvictionChurnSurvivalTest.test_rotating_selections_under_a_256_kib_ceiling_keep_the_child_alive` | delivered + full (3 cited cases run in --full only) | `03_selection_single` `03_selection_multi` | proven |
| 4.3 | the viewport background is the gradient from #bdc3c7 to #2c3e50 and geometry is what leaves it | `render` | `PixelEvidenceTest.test_background_gradient_and_geometry`, `test_cli_empty_session.EmptySessionFrameTest.test_the_png_is_the_gradient_row_by_row`, `test_cli_empty_session.EmptySessionWireTest.test_the_wire_png_is_the_gradient`, `test_cli_vram_pressure.TightBudgetPressureTest.test_the_session_still_answers_after_the_pressure` | delivered | `01_empty_viewport` | in flight |
| 4.4 | frame cost is visible to the user and rendering stops when the view is static; no minimum frame rate is set | `stats` `render` `camera` | `SyntheticSessionTest.test_documented_acceptance_chain`, `ControllerBehaviourTest.test_frame_surface_reports_measured_numbers`, `ControllerBehaviourTest.test_camera_state_is_composed_from_public_attributes` | delivered | `05_default_channel_hud` `08_idle_stopped` | proven |
| 4.5 | the full debug overlay set exists and every layer changes the drawn frame | `debug` `render` `select` | `NewVerbTest.test_debug_layer_grammar`, `PixelEvidenceTest.test_debug_layers_change_pixels` | delivered | no frame (reason below) | no frame |
| 5.1 | material map sampling reaches the drawn channels, so a bound base colour or normal map changes pixels | `material` `channel` `render` | `NewVerbTest.test_material_maps_round_trip`, `PixelEvidenceTest.test_material_maps_sample_into_the_colour_channels` | delivered | `09_material_editor` `09_materials_window` | proven |
| 5.2 | the visualization channel is switchable, availability follows the asset, and both voxel backends show the same set | `channel` `voxel_backend` `render` | `SyntheticSessionTest.test_channel_availability_follows_the_asset`, `PixelEvidenceTest.test_channels_are_mutually_exclusive`, `PixelEvidenceTest.test_boxes_and_compute_silhouettes_agree` | delivered | `06_channel_*` | proven |
| 5.3 | the vertex colour channel can be read raw or as a semantic id | `vertex_color` `channel` `render` | `NewVerbTest.test_vertex_color_modes`, `PixelEvidenceTest.test_vertex_color_modes_are_visible_on_screen` | delivered | `06_channel_vertex_color` | proven |
| 5.4 | alpha clip and double sided are user state, 0.333 by default, and 0.0 is a value rather than a sentinel | `material` `render` `select` | `NewVerbTest.test_material_double_sided_switch`, `PixelEvidenceTest.test_alpha_clip_discards_fragments` | delivered | `09_material_editor` | proven |
| 6 | one JSON object per line over stdin and stdout, a documented grammar, and an error reply instead of a traceback | `ping` `help` `quit` `load` `render` | `EnvelopeTest.test_ping_and_preload`, `test_cli_empty_session.EmptySessionWireTest.test_the_wire_answers_state_verbs_and_keeps_the_envelope`, `NewVerbTest.test_grammar_lists_the_new_verbs`, `GrammarErrorTest.test_each_error_path`, `test_cli_empty_session.EmptySessionPostureTest.test_a_machine_without_an_adapter_refuses_the_frame_in_one_line`, `ControllerBehaviourTest.test_command_surface_is_complete` | delivered | no frame (reason below) | no frame |
| 7.1 | dependencies, bindings and the asset directory are resolved at run time and reported, never hardcoded | `info` `stats` | `PackageEntryTest.test_info_flag_reports_the_real_backends`, `test_cli_empty_session.EmptySessionWireTest.test_the_wire_answers_state_verbs_and_keeps_the_envelope`, `PristineSessionTest.test_stats_reports_the_active_backends` | delivered | no frame (reason below) | no frame |
| 7.2 | large loads stay responsive: an asset can be parsed in the background and awaited without losing the session | `load_async` `wait` `info` `nodes` | `NewVerbTest.test_async_load_and_wait` | delivered | `02_loaded_window` | proven |
| 8.1 | the self test drives the CLI interface for all functionality | `load` `select` `render` `stats` `help` | `PackageEntryTest.test_selftest_flag_forwards_arguments`, `NewVerbTest.test_grammar_lists_the_new_verbs`, `SyntheticSessionTest.test_documented_acceptance_chain`, `ControllerBehaviourTest.test_command_surface_is_complete` | delivered | no frame (reason below) | no frame |
| 8.2 | nothing is reported green that was not measured on the real asset, and an absent asset is loud | `info` `render` `stats` | `AssetGateTest.test_missing_shipped_assets_are_not_green`, `RealAssetTest.test_container_truth_table`, `RealAssetTest.test_selection_of_real_nodes_renders`, `test_cli_empty_session.EmptySessionWireTest.test_the_wire_answers_state_verbs_and_keeps_the_envelope`, `PixelEvidenceTest.test_the_gpu_report_reaches_the_cli` | delivered | `11_saved_render_image` | proven |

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

* `1` - dev3, contracts 10.20 and 10.22: the CLI half landed in phase 8, where test_cli_empty_session.EmptySessionWireTest.test_the_wire_refuses_data_verbs_and_answers_frame_verbs draws 1280x800 from a session with no asset across the real --json-stdio boundary and EmptySessionFrameTest.test_the_png_is_the_gradient_row_by_row measures that png row by row, and tools/visual_acceptance.py now writes 01_empty_viewport from a presented frame (measured on this tree: the widget grab is 1280x701, top row (189, 195, 199), bottom row (44, 62, 80), within one lsb of the contract ramp); what is still owed is the ui half -- no ui test names the gradient the live window presents, and two cases in tests/test_ui_app.py still assert the frameless posture phase 8 replaced, which 10.22 says has to become the empty session producing the gradient frame and then standing down on the 400 ms idle budget
* `4.3` - dev3, contracts 10.20 and 10.22: the gradient behind an empty draw list is proven render-side by EmptyViewportFrameTest.test_the_frame_after_the_last_geometry_is_pure_gradient in tests/test_render_channels.py and, since phase 8, CLI-side by EmptySessionFrameTest.test_the_ui_door_returns_the_same_frame_as_the_verb, which shows the facade method the viewport tab calls answers the same frame the render verb does, plus PixelEvidenceTest.test_background_gradient_and_geometry; the live window shows it when the acceptance tool grabs it, and the ui side that asserts it in a test is being fixed on dev/3

The tooling half of those two rows is measured, not assumed. `python tools/visual_acceptance.py
--only 01 --allow-offscreen --out cache/tmp/va_empty` on this tree writes four shots, all
`ok`, from a window that loaded nothing: `01_empty_window`, `01_empty_viewport`, and the two
`01_empty_viewport_gradient_<size>` resize grabs. The tool's own manifest reports the frame
obligation met (`"settled": "presented"`, `requests` 2, `presented` 2, `unmet_count` 0, `owed` 0)
and reading the pixels of `01_empty_viewport.png` back gives the contract ramp row by row: 1280x701,
top row (189, 195, 199), bottom row (44, 62, 80), monotonic per channel, one least significant bit
from dev2's model against a tolerance of two (`harness.GRADIENT_LSB_TOLERANCE`), which is the same
figure the CLI's own PNG measures in `EmptySessionFrameTest`. That is the non divergence claim of
contract 10.20 held by two different front ends. The run exits **6**, and not because of the frame:
the archived baseline for `01_empty_viewport` is 2240x1206, so the size check fails against a
1280x701 grab, and `--only 01` leaves ten steps uncaptured. Size is the half dev4 can see from a
run; the content is the half contract 10.23 rules on, and dev4 measured it in the archived file
rather than take it on faith: `tools/pixel_baseline/01_empty_viewport.png` is 1206 rows by 2240
columns whose first and last pixel of row 0 and row 1205 are all `(10, 10, 10)`, i.e. `#0a0a0a`
top and bottom, 95 distinct colours in the whole frame and no trace of the `#bdc3c7` to `#2c3e50`
ramp. That baseline was cut while the controller refused the frame, so it freezes the defect the
fix removes: even with the size gate satisfied, a correct gradient frame cannot pass a
`BASELINE_MAX_MEAN_ABS` of 0.5 against black. `01_empty_viewport` has to be re-cut on the machine
that made it, or taken out of the gated subset and asserted by pixel shape, which is what 10.23
now requires; both are dev3's to do. The tool was also run with
`--allow-offscreen`, which its own warning says cannot sign off a desktop. Both belong to dev3
(Known limitations). The window's status bar still reads `no asset loaded - use File > Load atree,
or drop an .atree file here`, which is correct as a file state and is not what the viewport shows.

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
| `python -m tests.selftest` (delivered) | 732 pass, 7 skip (0 blocked), 2 fail, 0 error | 44.99 s recorded (exit 1, for the two cases below), of the 45 s budget. Nine runs taken while this work landed measured 43.05, 44.31, 44.67, 44.95, 44.99, 45.08, 45.20, 45.51 and 45.66 s, so four of the nine are over the guard: the 45.08 s one hit the guard entering `test_ui_docks` and never ran that suite, and the 45.20 s, 45.51 s and 45.66 s ones printed every case and then `the budget was exceeded, this run fails` without recording the tier. Known limitations |
| `python -m tests.selftest --quick` | 714 pass, 13 skip (0 blocked), 2 fail, 0 error | 40.97 s recorded, of the 45 s budget. Exit is not 0 only because of the two failures below; the missing asset evidence itself is stated, which is what exit 4 would be for |
| `python -m tests.selftest --full` | 739 pass, 0 skip (0 blocked), 2 fail, 0 error | 61.81 s recorded, of the 120 s budget |

Every non-green case belongs to `tests/test_ui_app.py` (owner dev3) and is named in Known
limitations. Two fail in every tier, deterministically, because phase 8 gave the viewport a
frame to show and they still assert the status line that used to be printed instead:
`TestCanvasLifetimeProbe.test_offscreen_launch_with_canvas_exits_clean` reports
`AssertionError: 'none' != 'no asset loaded - use File > Load atree, or drop an .atree file here'`,
and `TestRealAssetLaunch.test_an_untouched_window_reads_as_an_empty_session` reports the same
assertion with `''` where the hint used to be. A third dev3 failure mode is latent rather than
steady: when a probe child prints an `Error in CallLaterThread callback` line,
`TestCanvasLifetimeProbe` reads `self.probe_ok`, an attribute the class does not define, and the
case errors with `AttributeError: 'TestCanvasLifetimeProbe' object has no attribute 'probe_ok'`.
One `--full` run on this tree hit it three times, including in
`test_canvas_with_real_asset_exits_clean`, and the recorded `--full` run hit it not at all, because
that branch is only reached when the child already misbehaved. The dispatch recorded both as
dev3's, and dev4 does not edit that file.
`TestProcessExitCodes.test_the_forwarded_switches_build_the_window_they_describe` is a fourth case
in the same file that has nothing to do with the gradient: it waits for the window to report
`ready`, it passed in all nine default runs above, and it failed with `'running' != 'ready'` in
one of the `--quick` runs taken while this round landed and in one `--full` run that was sharing the
machine with a second suite.
The recorded quick and full runs quoted in the table have it passing. No cli,
static, core, render, material
or steps case fails in any tier, and the numbers below are quoted from the recorded 44.99 s run.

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
measured prints as `unmeasured`, never as zero (contract 9.5). On the tree above, from the ledger
blocks the recorded runs printed:

* `--full` over the delivered run: **7 extra cases, 14.85 s of case time, 16.82 s of wall
  clock**, which is the line the delivered run itself prints. The seven, with the seconds the
  recorded full run measured, are
  `RealAssetTest.test_other_tiers_load` 0.13 s, `TierSweepTest` 0.17 s (all four tiers loaded
  and framed through one live CLI session), and five `test_cli_vram_pressure` cases:
  `FullSelectionPressureTest` 8.64 s, `EvictionChurnSurvivalTest` 2.38 s,
  `FullSelectionEvictionTest` 2.43 s, and both `UnboundedCacheControlTest` cases (1.10 s and a
  0.00 s assertion). The gap is the sum of those seven, so a run that spends longer on the
  8.64 s case prints a longer gap. `--full` adds coverage, it
  does not deepen an assertion: no default case gets a weaker body when `--full` is off.
* the delivered run over `--quick`: **18 extra cases and 5.04 s of case time** for the current
  ledger pair (40.97 s quick against the 44.95 s default record that was on disk when that run
  wrote its block, so 3.98 s of wall clock; the wall clock
  is the noisier of the two numbers, because it also carries the Qt children, and the case-time
  figure is the one that adds up). The 18 are all the shipped asset tier: `RealAssetTest`,
  `FallbackParityTest`, the
  `GuiLinkageTest` window and `TightBudgetPressureTest`. That is what exit code 4 is for. The
  `--quick` run's own block lists the 13 cases it skipped and what each costs in the default
  tier: 5 of them are real default-tier cases worth 2.96 s, and the other 8 are `--full` cases the
  default tier skips too, so they print as `no recorded default run measures it either` instead
  of being handed seconds.

The phase 8 slice ruling (contract 10.8, this section) is core 4 s, render 4 s, ui 16 s,
cli 16 s, static 3 s and steps 2 s, which sums to the 45 s the default tier guards, and the
numbers below are quoted against it. `test_cli_vram_pressure` is not a separate line: its
default cases are inside the cli figure.

Every dev4 suite is green and no self test row is blocked: no contract member this run
depends on is still owed. The seven default skips are all tier gates, none is an asset gap
or a sibling's debt. The recorded default run measured
44.99 s against the 45 s guard, and nine runs taken while this work landed measured 43.05,
44.31, 44.67, 44.95, 44.99, 45.08, 45.20, 45.51 and 45.66 s. Four of the nine are over the guard,
which is the honest risk on this tree, and the 44.99 s run is the one the ledger recorded: it is
the first run taken after merging main's contract amendment (10.8 re-cut, 10.21 ratification,
10.22 and 10.23) and after the tier column landed in the map, both of which are in the delivered
tree (Known limitations).
One of those nine, the 44.31 s run, carried a `test_static_rules` matrix failure of dev4's own:
the README rows had not yet been regenerated from the map after a case moved. That is why the
requirement matrix above was regenerated from the guard's own helpers (`REQUIREMENT_MAP`,
`_matrix_row` and `_status_cell`) rather than retyped by hand,
and no recorded run of the final tree has a non-`test_ui_app` failure. The dev3
timing assertion that failed in two of the eight runs the previous page recorded passed in all
nine of these. A run whose `ATREEVIEWER_ASSETS`
points at an empty directory still passes every row it can (`--suite static`: 50 rules
across `test_static_checks` and `test_static_rules`, 55 rows with the five step rows, 0 fail)
and exits **4**, naming the missing tiers and both ways forward, which is the
negative case `AssetGateTest` proves from the outside.

Per suite, from the 44.99 s delivered run the tier block above prints as `this run`, against
the contract 10.8 slices this ruling sets:

| suite | items | ms | slice |
|-------|-------|----|-------|
| `test_cli_end_to_end` (dev4) | 89 pass, 2 skip | 13499 | cli 16 s |
| `test_cli_empty_session` (dev4) | 20 pass | 2544 | cli 16 s |
| `test_cli_vram_pressure` (dev4) | 7 pass, 5 skip | 1493 | cli 16 s |
| `test_static_rules` (dev4) | 32 pass | 335 | static 3 s |
| `test_static_checks` (dev4) | 18 pass | 1865 | static 3 s |
| `test_format_synthetic` (dev4) | 31 pass | 71 | core 4 s |
| `test_core_format` (dev1) | 121 pass | 2103 | core 4 s |
| `test_material_columns` (dev1) | 9 pass | 1163 | core 4 s |
| `test_channels_synthetic` (dev1) | 27 pass | 103 | render 4 s |
| `test_render_channels` (dev2) | 81 pass | 1284 | render 4 s |
| `test_render_debug` (dev2) | 45 pass | 1244 | render 4 s |
| `test_render_voxel` (dev2) | 29 pass | 245 | render 4 s |
| `test_ui_app` (dev3) | 64 pass, 2 fail | 14311 | ui 16 s |
| `test_ui_docks` (dev3) | 154 pass | 3074 | ui 16 s |
| steps, the four assets and the JSON demo | 5 pass | 1495 | steps 2 s |

Against the 10.8 slices on this tree, using that section's own grouping: core 3.44 of 4 s
(`test_core_format` 2103, `test_material_columns` 1163 and `test_format_synthetic` 71),
render 2.77 of 4 s, static 2.20 of 3 s, steps 1.50 of 2 s, dev4's cli trio 17.54 s against 16 s,
and dev3's ui pair 17.39 s against 16 s. `test_material_columns` is now charged to core,
which is what the ruling means by "core 4", and four of the six groups fit with room to spare.
The same section re-cut its figures from merged `d9a4f46`, where the tier ran at 37.02 s and 38.33 s
with core 3.50, render 2.98, ui 15.01, cli 13.09, static 2.09 and steps 1.49 s. Against that record
this tree moves core to 3.44 (-0.06), render to 2.77 (-0.21), static to 2.20 (+0.11, of which 56 ms
is the new tier column), steps to 1.50 (+0.01), the ui pair to 17.39 (+2.38) and the cli trio to
17.54 (+4.45, the phase 8 empty-session suite plus the end-to-end growth the section itself flags),
which is +6.66 s and lands the recorded run at 44.99 s: the 37 to 39 s the re-cut describes is what
main measured before phase 8 shipped, and dev4's numbers are the same tier after it.
The cli trio is the group dev4 owns and it is over the figure in the recorded run. Across the
nine default-tier runs it summed 15.92, 17.06, 17.23, 17.46, 17.54, 17.63, 17.69, 17.82 and
17.96 s, so only the
fastest run fits 16 s, and the spread is almost entirely `test_cli_end_to_end`: the same 89 cases
measured 11964 ms in the fastest run and 13973 ms in the slowest default-tier run, while
`test_cli_empty_session` (2481 to 2656 ms) and `test_cli_vram_pressure` (1459 to 1503 ms) are
steady. (Four standalone `--suite cli` runs on the final tree, where the 20-case empty-session
suite is present, summed 16.89, 18.02, 18.10 and 18.20 s of suite time and printed 18.34, 19.46,
19.54 and 19.64 s of wall clock in their `TOTAL` lines; a fifth run of the same filtered suite
printed 18.17 s of wall clock without leaving its per suite timers behind, and every one of them
reported 121 pass, 0 fail, 0 error and 7 skip. Three older standalone runs of the narrower suite
summed 15.91, 15.94 and
17.37 s for 17.30 to 18.77 s of wall clock. The cli figure
the ruling charges is the sum of the suite timers, not the wall clock, because the wall clock also
carries interpreter start and synthetic asset preparation.)
Two facts say where the cli seconds and the whole-tier risk come from. The ruling raised the cli
figure from 13 s to 16 s and charged the vram-pressure cases there, and this round added the
20-case empty-session suite on top of that: its 2544 ms is one cold wgpu device (about 2.5 s in
process on this machine) plus the frames it draws, in process and on the one shared wire child.
Within the trio `test_cli_end_to_end` fell from 12724 ms to 11964 ms in one run, because the
requirement map guard now lives in `test_static_rules` and the two `EnvelopeTest` children it
used to launch are answered by the empty-session wire child, and it measures 12.9 to 13.9 s in the
other six default-tier runs and 12.8 to 14.2 s in the standalone ones. And every process that
paints a
first frame pays 2 to 3 s of device and renderer construction inside that one command, which the
measured cost paragraph below breaks down. That is
the same reason the ui pair is over its slice: the live window presents a frame when it opens, and
two of dev3's cases still assert the posture this round replaced (Known limitations).

Requirement 8.2 asks for the default self test under 60 s. The recorded delivered run is
44.99 s, so **15.01 s of margin**; the nine runs taken while this work landed land at 14.34 to
16.95 s of margin under the 60 s requirement, and the 45 s contract 10.8 guard sits inside that
margin. `--full` runs against its own 120 s budget and is quoted in the tier table above. The
margin is under the 21 s the slice ruling anticipated, and the reason is arithmetic, not noise: the
10.8 slices sum to exactly the 45 s guard, so the guard is what a run bumps into long before 60 s
does. A run that leaves 1.95 s of slice room, as the fastest did, prints 16.95 s of margin; a run
that spends the whole budget prints 14.34 s and does not record its tier. The two slices at risk
are named above: the cli trio is 17.54 s in the recorded run and 17.96 s in the slowest, and the
ui pair is 1.22 to 1.70 s over its figure in files this branch does not own.

The measured cost of a frame is this machine's, not the tier's, and it was re-probed on the final
tree: an idle CLI child costs 0.17 s to start, and the **first `render` command in a fresh child
costs 1.95 to 3.08 s**, because that command is where the device and the renderer are built (2144 ms
for a 1280x800 png and 1952 ms for a 96x64 png in one pair of probes, 3078 ms for a 1280x800 png in
another). The draw inside that command is 69 to 72 ms at either size; a *later* 1280x800 `render`
costs 65 to 75 ms of command time and 0.25 to 0.29 ms of draw, and a later 96x64 one 2.1 to 2.4 ms.
In process, a cold `get_device()` measures 2.60 s, a warm one 0.0000 s, and a
`HeadlessController()` built before any frame 0.068 s with no device at all, while the first
`render_to_target(1280, 800)` on that warm device costs 0.482 s and the second 0.056 s. A synthetic
`load` costs 10 ms. So the cost
driver is the device, not the pixels, and the seconds phase 8 added are the frames the product
started painting. The measured deltas, case by case, from the recorded run: dev4's own
`GuiLinkageTest.test_offscreen_window_starts_loads_and_closes` is bimodal, 433 and 478 ms in two
runs and 1760 to 1770 ms in three, because the offscreen window now paints at startup and the case
only pays the frame when it lands inside its own wait; the four
live window cases in dev3's `TestProcessExitCodes` are 6.75 s of the ui pair, each one a real Qt
child whose viewport presents a frame before the window closes (the two dev3 assertions in Known
limitations are that presentation being seen), and `test_cli_empty_session` is 2544 ms of new
evidence: three in-process controllers and one live CLI child, all drawing the empty frame through
the single device the process caches.

Contract 10.8 says the owner trims setup and child process cost rather than assertions, so
the candidates are named and measured. Two are in dev4's own files and one belongs to dev2:

* `GuiLinkageTest.test_present_application_shell_starts_and_closes` (1757.3 ms) and
  `GuiLinkageTest.test_exit_after_bounds_the_live_shell` (1823.2 ms) each launch a real Qt
  child. Merging them into one child that answers both questions saves about 1.7 s, and the
  file is dev4's; dev4 did not take it, because those two cases are two independent live
  launches of the shell and of its exit code, and collapsing them is a pooling ruling the owner
  of 10.8 should make rather than one dev4 assumes at delivery;
* `RealAssetTest.test_selection_of_real_nodes_renders` (1497.2 ms) is the first case to select
  shipped asset nodes in a live child, and it is the whole of the row 4.2 evidence, in a dev4
  file. Cutting it would be cutting an assertion, which 10.8 does not allow;
* the 1.15 s per-process device initialisation is dev2's `get_device` path. A device pool shared
  across processes is not available, so the only lever there is fewer painting processes, which
  is the same argument as the first bullet.

What dev4 already did for the clock is move the requirement map guard out of the cli tier
into `test_static_rules`, and fold the two `EnvelopeTest` children that used to answer the
state verbs and the reply envelope into the empty-session wire conversation, which is why
`test_cli_end_to_end` measured 11964 ms in the fastest run of this round where the previous round
measured 12724 ms for a narrower suite, while the evidence went from six replies to twenty nine. The
static tier pays 0.34 s (335 ms in `test_static_rules`, 32 rules; 267 to 303 ms before the tier
column landed, 335 ms in both runs of the delivered tree) instead of the 0.7 s of cli
time the guard used to cost, because the guard parses each source once and walks each function
body instead of reparsing it per assertion, and because the class and decorator lookups are
memoised per file. The suites are pooled anyway: a fresh CLI child costs
0.17 s and its first frame 1.95 to 3.08 s, and the new suite keeps its whole live conversation in one
child.
Every GUI child sets `ATREEVIEWER_GUI_EXIT_AFTER_MS` and waits
at most 15 s, which is contract 10.7's rule against a hung subprocess. The exit codes,
including the `4` for a run with no shipped asset evidence and the `3` for a run that stops
at its guard, are in the table above; the 45.51 s run quoted above is a live witness of the
`3`, printing `the budget was exceeded, this run fails` and refusing to record its tier.

What `--full` buys, item by item, with the seconds it measured (the same seven rows and
seconds the delivered run's `tiers` block prints as the cases it does not measure):
`test_other_tiers_load` decodes A, B and C in process and compares instance, node and
cluster counts (0.13 s);
`TierSweepTest` loads all four tiers through the live CLI session, cross checks `info`
against `nodes` and draws a 128 px frame on each (0.17 s; measured loads 57.6, 60.3, 16.6
and 8.8 ms for A, B, C and D over 1237, 843, 639 and 167 clusters, coverage 0.04327,
0.03687, 0.05994 and 0.05652);
`FullSelectionPressureTest` selects all 2361 nodes of tier A on the shipped 1 GiB cache
budget, which today ends in a stated refusal at 1009.5 MiB live and 354
evictions, then proves the session still draws (8.64 s, of which the pressuring frame itself is
8.11 s); `FullSelectionEvictionTest` selects
all 291 nodes of tier D under a 2 MiB ceiling and asserts the eviction counters and the
gradient after the clear (2.43 s, 291 uploads, 290 evictions, 900.5 MiB retired, the pressuring
frame covering 0.07092);
`EvictionChurnSurvivalTest` rotates 24 node windows over
12 frames under a 256 KiB ceiling (2.38 s, 288 uploads, 287 evictions and 911.5 MiB retired in
that run, no refusal, the child exiting 0); `UnboundedCacheControlTest` is the negative control in two parts, a
cache with `ATREEVIEWER_GPU_CACHE_BYTES=-1` that grows to 5.2 MiB over 8 entries and retires
nothing, and a repeat of the same unchanged selection that is served from those entries
(`geometry_cache_hits` 16 against 8 uploads), together 1.10 s. The name therefore means "the
expensive tiers", not "deeper assertions", and the delivered default run keeps every claim it
makes provable inside its guard: the select-all eviction case stays in `--full` because its
2.43 s would take dev4's cli trio from 17.54 s to 19.97 s against a 16 s allocation, and the
default tier keeps `TightBudgetPressureTest`, which asserts the same three things (nonzero
`geometry_evictions` and `geometry_evicted_bytes`, a correct frame, and the gradient after the
selection is cleared) over 8 nodes at a 4 MiB ceiling and accounts for 1.17 s of the
pressure suite's 1.48 s in the recorded default run. `--quick` never reads the
shipped assets.
Suites are plain `unittest`, pytest is not used anywhere
(`tests/test_static_checks.py` fails the build if it comes back).

A missing GPU driver or adapter is a failure, never a skip, in the pixel suites that
existed before phase 8: `harness.require_gpu` raises and the pixel suites report that the
machine cannot produce the evidence. `tests/test_cli_empty_session.py` is the exception the
phase 8 dispatch asked for: its two drawing classes call `harness.gpu_adapter_present()` in
`setUpClass` and raise `SkipTest` naming that helper and contract 9.4 when no adapter is
enumerated, which costs 13 of the suite's 20 cases on a GPU-less box and leaves the seven
`EmptySessionPostureTest` cases running anywhere (the exact data refusals, the refusal that
built no renderer and touched no device, the adapter-less one line refusal at both frame doors,
the in flight answer, the state verbs, the gradient constants, the bad size and incomplete line
errors). The two policies disagree and dev4 does
not own contract 9.4; on the machine this page measures, which enumerates an adapter, all 20
cases run and the suite reports no skip. Exit code 0 with no asset loaded is proven by
`EnvelopeTest.test_ping_and_preload`, which needs no device.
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
three tiers for 0.27 s. Half of it enforces contract 10.21 (every numbered
requirement keeps a row, no verb is left outside the map, every cited test and frame
is live, every gap states a human reason instead of silence, and this README mirrors
the map row for row); the other half enforces the ownership half of 10.21 (only
`cli/protocol.py` defines a requirement universe, the frozen member copies may not
grow, and the material and degraded-LOD answers are read from their owners), and the phase 8
verb posture: only the frame
verbs may answer with nothing loaded, the frame verbs guard on the frame session and
not on a resource, the data refusal keeps its exact text, no device is reached before
the first frame request, the GUI and the CLI share one frame door, the 1280x800
gradient figure is the contract's, and the empty session evidence lives in the suite
the ruling names (`EmptySessionFrameRuleTest`, seven rules).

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
* Phase 8 retired the limitation this page used to record as a dev3 diagnostic problem: the live
  window no longer logs `render failed: RuntimeError: controller offers no render path`, because
  `render` and `render_to_target` now answer with nothing loaded (contract 10.22, on the 10.20 split). It replaced
  that with three stale dev3 expectations, which dev4 does not edit:
  `TestCanvasLifetimeProbe.test_offscreen_launch_with_canvas_exits_clean` fails in every tier
  (`FAIL 1.1` to `FAIL 1.4`) asserting `AssertionError: 'none' != 'no asset loaded - use File >
  Load atree, or drop an .atree file here'`, and
  `TestRealAssetLaunch.test_an_untouched_window_reads_as_an_empty_session` fails in every tier
  (`FAIL 77.9` to `FAIL 81.3`) with the same assertion against `''`. Both read the status hint
  `atreeviewer/ui/status_text.py:28` publishes for a session that has no frame, and the session
  now has one: that case's own probe line prints `'frames': 1, 'idle': False, 'pump': True,
  'channel': 'shade', 'items': 0, 'canvas': 'QRenderWidget', 'canvas_error': ''` in every run
  measured for this page (`last_ms` 0.253 to 0.429), which is an untouched window presenting one
  frame of nothing drawn. The third is
  `AttributeError: 'TestCanvasLifetimeProbe' object has no attribute 'probe_ok'` in three
  `--full` cases (`test_canvas_with_real_asset_exits_clean` 2320.2 ms,
  `test_closing_the_viewport_tab_releases_the_renderer_and_exits_clean` 0.8 ms,
  `test_offscreen_launch_with_canvas_exits_clean` 0.8 ms), which the phase 8 dispatch already
  recorded as dev3's. Separately, the docstring at `tests/test_ui_docks.py:1332` still describes
  the empty viewport as not drawn; the class it documents now asserts the gradient and passes, so
  only the prose is stale.
* `tools/visual_acceptance.py` (owner dev3) compares its empty viewport shot against
  `tools/pixel_baseline/01_empty_viewport.png`, archived at 2240x1206. That is this same viewport
  at a device pixel ratio of 1.75 (`1280 * 1.75 = 2240`) rather than the 1.0 of the run measured
  above, and the dock layout differs by a dozen pixels, so the size check fails with
  `size 1280x701 vs 2240x1206` and the tool exits 6 even though all four empty shots wrote `ok`
  and the pixels are the contract gradient. Behind the size problem is the one contract 10.23
  names: the archived file is `#0a0a0a` at the top row and at the bottom row (dev4 measured
  `(10, 10, 10)` for the first and last pixel of rows 0 and 1205, 95 distinct colours, no ramp),
  because it was captured while the controller still refused the frame, and `01_empty_viewport`
  sits in `BASELINE_SUBSET` under `BASELINE_MAX_MEAN_ABS` 0.5. The baseline therefore gates the
  defect and would fail the fix. The archive has to be recaptured on the machine that made it, or
  the step has to leave the gated subset and assert pixel shape, which is what 10.23 asks for.
  dev4 ran the tool and read the archived png to state this and does not edit either file.
* The delivered tier is now the tight one, and dev4 says so rather than quoting only the run
  that fits: nine default runs measured 43.05, 44.31, 44.67, 44.95, 44.99, 45.08, 45.20, 45.51 and
  45.66 s against
  the 45 s contract 10.8 guard. Five fit and four did not, and the four that did not are all
  honest: the 45.08 s run printed `BUDGET EXCEEDED: selftest budget 45.0s exceeded while running
  suite test_ui_docks`, never ran that suite, exited 3 and refused to record its tier; the 45.20 s
  run printed every case, `the budget was exceeded, this run fails`, and exited 3; the 45.51 s run
  is that same shape on the delivered tree, printing `TOTAL 732 pass, 2 fail, 0 error, 7 skip (0
  blocked) in 45.51s of the 45s budget` and `tiers: default not recorded` with exit 3; the 45.66 s
  run is the pre-fix shape of the same problem, where `steps demo` failed with
  `ReplyError: no reply to 'render 64 64 ...' within 0.6s` because the per line wait was clamped
  by the tier's remaining seconds, which this round fixed by giving the demo child its own
  `DEMO_CHILD_BUDGET_S` (the six later runs that reached the steps group pass the demo at 1439,
  1449.9, 1454, 1468, 1483 and 1484.0 ms, and the 45.08 s run never reached it). The case
  outcomes are otherwise deterministic: 732 pass, 7 skip and the same two dev3 failures in every
  run of the final tree, and `--suite cli` reports 121 pass, 0 fail, 0 error, 7 skip in each of its
  five runs. The async timing case named in the bullet
  above failed in two of the eight pre-phase-8 runs, passed in all nine default runs of this
  round, and failed in one of the `--quick` runs taken while this round landed; the 40.97 s `--quick`
  record the tier table quotes has it passing. What has no
  headroom is the guard, because the phase 8 slice figures sum to exactly 45 s while the two
  groups at the top of the range (cli 15.92 to 17.96 s of 16, ui 17.22 to 17.70 s of 16) measure
  over their own figures in the runs recorded for this page. Either the guard gains a few seconds
  of slack, still inside the 60 s of requirement 8.2, or the painting processes in those two
  groups are pooled; dev4 does not own the ui suites and does not cut an assertion to make a
  clock.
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

