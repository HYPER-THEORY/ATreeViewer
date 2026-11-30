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
In the tree this page measures (main `7ab3437`: the contract 10.8 re-cut, the 10.21 ratification
and the 10.22 to 10.25 rulings, the dev4 phase 8 and phase 10 commits, the dev3 phase 9 to 12
work, and dev1's core strictness commit `331dbf7`, which stamped later than its own merge and
never reached main until it was integrated after the fact as `94e3e9c` and audited in contract
10.29; on top of it the dev4 phase 14 load witness `4a5ee27`, which contract 10.30 dispatched) all eight debt
rows read RESOLVED and the blocked
table is empty, so that mechanism currently has nothing to say.

Requirement 1 through 8 have a row each in the coverage map under `Commands` below,
and `tests/test_static_rules.py` fails the run when a row loses its verb, its test,
its acceptance frame or its stated reason. The delivered run is the default
invocation of `tests/selftest.py`; `--quick` and `--full` are the same suite with
cases removed or added, the summary prints which cases the run being reported
did not measure, and every recorded number prints with the load witness of contract 10.30 beside
it.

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
python -m tests.selftest                   # the whole self test, 42.80 s against a 45 s guard
                                           # on a desktop measuring load witness 1.06x stall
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
requirement has no picture to point at and says why below. No row is `in flight` on this
tree; the paragraph after the table records what closed the two rows that were.

The brief itself is not checked into this repository, so a row whose wording is only backed
by a contract ruling says `INFERRED` in its `basis` field rather than pretending to quote
the brief: 10 of the 18 rows are tied to a ruling, 8 are dev4's narrowest reading of the
number against the API that answers it.

| req | what dev4 reads it to mean | CLI verbs | test that runs it | tier | visual_acceptance frame | status |
|-----|------------------------------|-----------|--------------------|-----------------------|--------------------------|--------|
| 1 | the tool is an application window with docks that opens with no asset loaded | `tab` `layout` `stats` `render` | `test_cli_empty_session.EmptySessionWireTest.test_the_wire_answers_state_verbs_and_keeps_the_envelope`, `test_cli_empty_session.EmptySessionWireTest.test_the_wire_refuses_data_verbs_and_answers_frame_verbs`, `test_cli_empty_session.EmptySessionFrameTest.test_the_png_is_the_gradient_row_by_row`, `GuiLinkageTest.test_offscreen_window_starts_loads_and_closes` | delivered | `01_empty_window` `01_empty_viewport` | proven |
| 2 | the .atree container is read from disk: header, array table, lz4 framing, and a rejected file states why | `load` `info` `nodes` | `RealAssetTest.test_header_counts_and_arrays`, `test_cli_empty_session.EmptySessionWireTest.test_the_wire_answers_state_verbs_and_keeps_the_envelope`, `MalformedContainerTest.test_bad_magic`, `FallbackParityTest.test_the_fallback_never_replaces_the_default_reader` | delivered | `02_loaded_window` `02_viewport_after_load` | proven |
| 3.1 | geometry is a node tree whose leaves carry representations, mesh clusters and voxel clusters, in the stored order | `nodes` `representations` `describe` | `RealAssetTest.test_hierarchy_semantics`, `RealAssetTest.test_representations_follow_the_stored_order`, `RealAssetTest.test_selection_of_real_nodes_renders`, `SyntheticSessionTest.test_full_chain` | delivered | `02_hierarchy_tab` | proven |
| 3.2 | exactly one representation per node is chosen for drawing, and the choice can be changed and cleared | `pick` `select` `unselect` | `SyntheticSessionTest.test_selection_and_representation_rules`, `SyntheticSessionTest.test_pick_defaults_to_the_selected_node` | delivered | `04_representation_list` `04_representation_switched` | proven |
| 4.1 | the hierarchy is browsable outside the GUI: counts, bounds, instances and per node detail | `nodes` `describe` `info` | `RealAssetTest.test_hierarchy_semantics`, `SyntheticSessionTest.test_full_chain`, `PristineSessionTest.test_describe_reports_null_for_an_unmeasured_metric` | delivered | `02_hierarchy_tab` `02b_selected_node_keeps_its_name` | proven |
| 4.2 | selecting nodes draws them, and a selection that overflows device memory is stated and survived, not crashed | `select` `render` `stats` | `RealAssetTest.test_selection_of_real_nodes_renders`, `test_cli_vram_pressure.TightBudgetPressureTest.test_crossing_the_budget_evicts_and_reports_it`, `test_cli_vram_pressure.TightBudgetPressureTest.test_the_session_still_answers_after_the_pressure`, `test_cli_vram_pressure.FullSelectionPressureTest.test_selecting_every_node_states_its_limit_and_the_session_recovers`, `test_cli_vram_pressure.FullSelectionEvictionTest.test_every_node_of_the_asset_evicts_and_the_scene_still_clears_to_the_gradient`, `test_cli_vram_pressure.EvictionChurnSurvivalTest.test_rotating_selections_under_a_256_kib_ceiling_keep_the_child_alive` | delivered + full (3 cited cases run in --full only) | `03_selection_single` `03_selection_multi` | proven |
| 4.3 | the viewport background is the gradient from #bdc3c7 to #2c3e50 and geometry is what leaves it | `render` | `PixelEvidenceTest.test_background_gradient_and_geometry`, `test_cli_empty_session.EmptySessionFrameTest.test_the_png_is_the_gradient_row_by_row`, `test_cli_empty_session.EmptySessionWireTest.test_the_wire_png_is_the_gradient`, `test_cli_vram_pressure.TightBudgetPressureTest.test_the_session_still_answers_after_the_pressure` | delivered | `01_empty_viewport` `01_empty_viewport_gradient_*` | proven |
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

* `1` - the window itself is a ui object; the CLI carries the session and tab state, and the shell itself is covered by GuiLinkageTest.test_offscreen_window_starts_loads_and_closes and by the windowed cases in tests/test_ui_app.py
* `4.4` - stopping the render loop on an idle view is a ui and render behaviour; the CLI reports measured frame cost and never asserts a frame rate
* `7.1` - Qt binding selection is decided by the ui process; the CLI reports which bindings and backend it resolved

Four rows have no acceptance frame of their own. Ruling 10.21 asks for a human reason
instead of silence, so `REQUIREMENT_FRAMES` holds one for each and this is that text
verbatim:

* `4.5` - the debug overlay has no acceptance step of its own on main: step_channels and step_materials never toggle a layer, so the overlay is proven by tests/test_render_debug.RealAssetOverlayTest pixel diffs and by the CLI debug verb instead
* `6` - the JSON protocol is a pipe with no window, so there is nothing to photograph; the envelope is proven by EnvelopeTest and by the documented demo chain in tests/selftest.py
* `7.1` - which Qt binding won is process state the tool reports in its manifest rather than a frame; the window frames above only exist because the resolved binding drew them
* `8.1` - requirement 8.1 is about the self test itself: its frames are every other row of this table, and its own proof is the suite output plus SyntheticSessionTest.test_documented_acceptance_chain

No row is in flight on this tree. `ACCEPTANCE_IN_FLIGHT` is empty because the two rows that
were open at phase 8 closed in phase 9, and the closure is recorded rather than asserted: the
CLI half of both rows landed in phase 8, where
`test_cli_empty_session.EmptySessionWireTest.test_the_wire_refuses_data_verbs_and_answers_frame_verbs`
draws 1280x800 out of a session holding no asset across the real `--json-stdio` boundary and
`EmptySessionFrameTest.test_the_png_is_the_gradient_row_by_row` measures that png row by row
(row `4.3` leans on the same pair plus `PixelEvidenceTest.test_background_gradient_and_geometry`
and `EmptySessionFrameTest.test_the_ui_door_returns_the_same_frame_as_the_verb`, which shows the
facade method the viewport tab calls answers the same frame the render verb does, and on
`EmptyViewportFrameTest.test_the_frame_after_the_last_geometry_is_pure_gradient` render-side). The
ui half landed on `418f9dc`, where `tests/test_ui_app.py` finally names the frame the live window
presents: `TestRealAssetLaunch.test_an_untouched_window_reads_as_an_empty_session` asserts an
untouched window reports an empty `frame_error`, `frames >= 1`, `presented >= 1`,
`tab.frame_source() == "render_to_target"` and `frame["asset"] is None`, then reads the gradient row
by row, and `TestCanvasLifetimeProbe.test_offscreen_launch_with_canvas_exits_clean` pins single
values (`empty_word == "presented"`, `empty_debt == "0"`, `target_settled == "presented"`,
`target_unmet == "0"`, `target_idle_note == NO_ASSET_HINT`, `loaded_asset ==` the asset name) where
it used to assert the frameless posture phase 8 replaced. Contract 10.24 is the ruling that the
empty session has to state itself in the shell as well as on the canvas, and 10.25 is the ruling
that an archived baseline may not gate a number the product is allowed to change.

The frame side is measured, not assumed. `python tools/visual_acceptance.py --out cache/va_dev4_main`
on this tree (main `7ab3437`, run for this page) is the full real-window capture, with no offscreen
flag involved, and its summary is quoted on this page rather than paraphrased. Step 01 captures the
empty session at three sizes:
`01_empty_window` records the status bar `no asset loaded - use File > Load atree, or drop an
.atree file here` on a 1280x800 window at dpr 1.75, and the `01_empty_viewport_gradient_*` family
writes one readback per size through the tab's own `capture_png` door rather than a photograph of a
widget holding a GPU surface. Reading those pngs back gives the requirement 4.3 ramp: top
(189, 195, 199), middle (116, 128, 139), bottom (44, 62, 80), monotonic per channel, and the
manifest reports `empty_viewport_gradient.state == "gradient"` with presented/requests of 1/1, 2/2
and 3/3 and empty `waiting_on` and `reason` -- the frame debt is met at every size, which is what
contract 10.22 demands of an empty session. The earlier narrative on this page -- a 1280x701 widget
grab, a run that exited 6, and an archived `01_empty_viewport.png` that was uniform `#0a0a0a` --
described the tree before phase 9. The baseline has since been re-recorded against the gradient
frame, so the size check and the content check agree instead of one of them freezing the defect the
fix removes, and `--allow-offscreen` is no longer how either row is evidenced (Known limitations).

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
this run did not measure. Above its first case the run also prints the machine condition its seconds
are being measured under, the load witness of contract 10.30, and the tier block repeats it beside
every recorded number; a run that could not measure one records no tier. `--full` asks for a 120 s guard of its own by default, because it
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

Measured on dev/4 fast forwarded onto main `7ab3437` and carrying the contract 10.30 load
witness (`4a5ee27`), on CPython 3.13.11, an
NVIDIA RTX 4060 Laptop GPU through Vulkan and
offscreen Qt, with the four shipped assets present. **The delivered run is the default
invocation**: that is the number contract 10.16 signs off on, and the other two tiers are
the same suite with cases removed or added, never the same cases run weaker. Every seconds
figure below now arrives with the machine condition that produced it, read from the witness
line that run printed, so a slow number on a busy desktop and a slow number in the tier are
distinguishable without re-running anything; the subsection
[The load witness](#the-load-witness) states what that number is and what it cannot say.

| invocation | items | wall clock | condition the seconds were measured under |
|------------|-------|------------|-------------------------------------------|
| `python -m tests.selftest` (delivered) | 775 pass, 7 skip (0 blocked), 0 fail, 0 error | 42.80 s and exit 0, of the 45 s budget, which is the 14:33:59Z record this page quotes; six runs were taken on this tree for this page, two finished at 41.73 and 42.80 s (775 pass / 0 fail / 0 error / 7 skip, exit 0 each), three stopped at the guard at 45.26, 45.86 and 46.46 s (exit 3, tier not recorded, no case failed) and one wide `--budget 180` probe finished at 156.40 s (exit 1, 3 fail and 1 error, all four of them child-process cost cases in `test_cli_end_to_end`). Because the last two runs of this page were stops, the `default` entry in dev4's local ledger is currently `unmeasured` -- the mechanic the block below documents -- and the next finishing run restores it. The phase 13 record this row replaces was 763 pass / 0 fail / 0 error / 7 skip with 41.05 s recorded, ten runs of it (six finished at 40.72, 41.05, 42.17, 43.55, 44.06 and 44.91 s, four stopped at 46.33, 46.41, 48.11 and 49.58 s); that record was taken on the same core tree before the twelve witness cases existed and before any run stated its condition, so it stays history and is not this row's number. Contract 10.29 records four quiet runs of the pre-witness tree at 37.07 to 39.02 s and contract 10.30 records the leader's loaded run of it at 45.77 s | 41.73 s at 1.05x stall and 42.80 s at 1.06x, both inside the 1.60 quiet band: a desktop with the team's own tool calls running and nothing else heavy. The 45.86 s stop read 1.75x, above the band, with six short-lived CPU competitors dev4 started for the probe; the 156.40 s run read 6.22x with sixteen of them. The two later stops read 1.07x and 1.04x, **inside** the band, and this page reports that rather than hiding it: a spot sample taken before the first child exists cannot describe a machine that becomes busy halfway through a run, which is limit two of [The load witness](#the-load-witness) |
| `python -m tests.selftest --quick` | 757 pass, 13 skip (0 blocked), 0 fail, 0 error | 35.29 s recorded, exit 0, of the 45 s budget. The shipped assets are absent by construction here and the run says so, which is what exit 4 would be for on a run that did not opt out | 1.01x stall, inside the 1.60 quiet band, same desktop as the runs above |
| `python -m tests.selftest --full` | 782 pass, 0 skip (0 blocked), 0 fail, 0 error | 66.22 s recorded, exit 0, of the 120 s budget | 1.04x stall, inside the 1.60 quiet band, same desktop |

Six delivered-tier runs were taken on this tree for this page and they are reported as measured,
not averaged: 41.73 and 42.80 s each printed 775 pass / 0 fail / 0 error / 7 skip (0 blocked) and
exited 0, three runs stopped at the 45 s guard at 45.26, 45.86 and 46.46 s, each printing `the budget
was exceeded, this run fails` with `tiers: default not recorded`, and each exiting 3, and one
`--budget 180` probe finished at 156.40 s and exited 1 with 771 pass / 3 fail / 1 error. No case failed
in the three runs that used the guard the tier ships with. The recorded run the table above quotes is
the 42.80 s one, named by its `2026-11-30T14:33:59Z` ledger timestamp, because the ledger order across
the six runs is itself worth stating: the 156.40 s probe recorded itself as `default` (exit 1, `under a
raised --budget 180.00 rather than the tier guard 45` in its own tier line), the 41.73 s run recorded
over it, the 45.86 s stop then **dropped** the tier and printed `default  unmeasured (no recorded run of
this tier in .../tier_ledger.json)` until the 42.80 s run put a finishing record back, and the two stops
taken after it -- 45.26 s inside `test_ui_docks`, 46.46 s inside `test_ui_app` -- dropped it again, so
dev4's local `default` row read `unmeasured` when this page was written and the next finishing run
restores it. The case count moved from the 763 this page last
recorded because of twelve cases dev4 added for contract 10.30: seven `LoadWitnessTest` cases in
`tests/test_cli_end_to_end.py` and five `LoadWitnessWiringTest` rules in `tests/test_static_rules.py`,
504 ms of measured case time between them (485.7 ms and 18.3 ms in the recorded run).

The clock did not reproduce the quiet figure of contract 10.29, and this page now states the
condition rather than arguing about it: the two finished runs read 1.05x and 1.06x stall, inside the
1.60 quiet band, on a desktop with the team's own tool calls running. Three runs stopped at the guard
and only one of the three calls itself loaded. The 45.86 s stop is the case the
leader's brief asks to be distinguishable from a tree regression, and the run says it out loud first on the
line above its own case table --

```
  load witness 1.75x stall (cpu ratio 0.93x, 40 bursts of 20000 iters, median 1.728 ms worst 3.022 ms, wall 72.4 ms against cpu 78.1 ms) -- above the 1.60 quiet band, this run's seconds describe a loaded machine
```

-- with six short-lived CPU competitors dev4 started and killed for the probe, and the guard stopped
it at 45.86 s inside `test_ui_app` (`BUDGET EXCEEDED: selftest budget 45.0s exceeded while running
suite test_ui_app`) with no case failed. The same tier at sixteen competitors measured 6.22x, took
156.40 s and lost four child-process cases (`GuiLinkageTest.test_offscreen_window_starts_loads_and_closes`
to an 18 s `subprocess.TimeoutExpired`, `GuiLinkageTest.test_exit_after_bounds_the_live_shell` and
`GuiLinkageTest.test_present_application_shell_starts_and_closes` to the same child window, and
`RealAssetTest.test_selection_of_real_nodes_renders` on `14878.22 not less than 8000.0` of frame
cost). Those four are what contention does to the tier, named as contention rather than absorbed as a
threshold: 10.28 is the contract that calls the timing gates a contention property. The static pair
reads 2.67 s in the recorded run and 3.88 s in the six-competitor one against its 3 s allocation, so
the band's own threshold moves with the machine too. The two stops taken after the recorded run printed
the opposite of that sentence, and they are the honest negative result of this phase rather than runs
this page drops:

```
  load witness 1.07x stall (cpu ratio 1.04x, 40 bursts of 20000 iters, median 1.626 ms worst 1.738 ms, wall 65.2 ms against cpu 62.5 ms) -- inside the 1.60 quiet band
  BUDGET EXCEEDED: selftest budget 45.0s exceeded while running suite test_ui_docks
  TOTAL 4 pass, 0 fail, 0 error, 0 skip (0 blocked) in 45.26s of the 45s budget
  tiers: default not recorded, this run stopped at the 45s budget, so its case list is a prefix of the tier rather than the tier

  load witness 1.04x stall (cpu ratio 0.88x, 40 bursts of 20000 iters, median 1.717 ms worst 1.787 ms, wall 68.8 ms against cpu 78.1 ms) -- inside the 1.60 quiet band
  BUDGET EXCEEDED: selftest budget 45.0s exceeded while running suite test_ui_app
  TOTAL 4 pass, 0 fail, 0 error, 0 skip (0 blocked) in 46.46s of the 45s budget
```

Both stopped runs call their own condition quiet and then exceed the guard, which is the witness's
boundary stated plainly rather than tidied away: it samples before the first child process of the tier
exists, so it describes the machine at the start of a run, not the run. It separates the leader's loaded
condition from a tree regression -- 1.75x and 6.22x are printed by the runs they measure -- and it does
not promise a finish; the guard is what stops a run and exit 3 is what says so. Their `TOTAL 4 pass`
line is not a case tally: a guard stop loses `run_suites`' per-suite results and only the four `steps`
rows survive into the item table, which is the same `4 pass` the phase 13 block further below explains
and pre-existing behaviour this phase left untouched -- and one more reason the tier refuses to record a
stopped run instead of recording a prefix of one. What phase 8 dispatched to dev3 is paid: the two cases that asserted the status line an empty
session used to print instead of the frame it now draws --
`TestRealAssetLaunch.test_an_untouched_window_reads_as_an_empty_session` and
`TestCanvasLifetimeProbe.test_offscreen_launch_with_canvas_exits_clean` -- assert the presented
gradient frame and pin single settled values, which is the posture contract 10.24 states. The dead
tolerance branch contract 10.23 named is gone the way that ruling asks: the three rules moved into
a pure `_exit_noise_findings` helper that `TestExitNoiseClassifier` feeds with child output on
purpose, so the filter that only ever ran when the rendercanvas exit race happened now runs on every
tier, and the `self.probe_ok` line that turned tolerated noise into three errors in one of two runs
of the same commit no longer exists. `TestProcessExitCodes.test_the_forwarded_switches_build_the_window_they_describe`
is the one ui case with a timeout history (`'running' != 'ready'` in one `--quick` run and in one
`--full` run that shared the machine with a second suite during phase 8); it passed in both finished
default runs, in the `--quick` run and in the `--full` run taken for this page, and the 45.86 s stop
never reached it; it rides a shared
pre-started child now, so it measures 0.2 ms in the recorded run. No cli, static, core, render,
material or steps case fails in any tier **at a witness inside the quiet band**, and the numbers
below are quoted from the recorded 42.80 s run.

`--full` now carries its own 120 s guard by default (`FULL_BUDGET_S` in
`tests/selftest.py`, `--budget` still overrides): the delivered run is what contract 10.8
budgets at 45 s, and asking the wider tier to fit the narrower tier's clock would only
produce a run that stops half way. A run that does stop at its budget exits **3** and
refuses to record its tier, because a prefix of a tier is not that tier:

```
  TOTAL 4 pass, 0 fail, 0 error, 0 skip (0 blocked) in 48.11s of the 45s budget
  the budget was exceeded, this run fails

  tiers: default not recorded, this run stopped at the 45s budget, so its case list is a prefix of the tier rather than the tier
    raise the guard with --budget 105 or run the narrower tier
```

All four stopped in the same place, printing `BUDGET EXCEEDED: selftest budget 45.0s exceeded
while running suite test_ui_docks` before the summary, so the suites after it never ran and the
case table holds only the four `steps` rows -- that is why the TOTAL line above reads `4 pass`
while the per suite lines earlier in the same log each printed 0 fail and 0 error. The abort also
drops the tier from the ledger, which is why a stopped run's block can print
`default  unmeasured (no recorded run of this tier in .../cache/selftest/tier_ledger.json)`: the
48.11 s run showed exactly that, because the 49.58 s stop ahead of it had removed what the 44.91 s
and 43.55 s runs recorded, and the record only came back with the 44.06 s run after it.

### The load witness

Contract 10.30 dispatches the problem that a 41 s tier and a 45.8 s tier look identical in this
README and are not the same statement about the tree. `tests/harness.py` now measures the machine
the run is standing on, `tests/selftest.py` records what it measured beside `total_s` in
`cache/selftest/tier_ledger.json`, and every tier line prints it, so the seconds a run reports
arrive with the condition that produced them. Nothing about the gate changed: the guard is still
45 s, `--budget` still only raises it, a stopped run still exits 3 and still refuses its tier, and
no figure in this page is divided by the witness. The witness explains a number and never cancels
one: `LoadWitnessWiringTest.test_the_guard_and_the_exit_codes_are_untouched` fails the run if the
45 s guard, the 120 s `--full` guard or any of the five exit codes moves, and
`test_the_record_carries_the_witness_and_refuses_without_one` fails it if a default ratio ever
appears in `record_tier`.

What it measures is a **dispersion of identical work**, not a machine identity. `load_witness()`
runs forty bursts of exactly the same bounded workload (a 20000-step integer congruence with a
`sqrt` every 128 steps and a 128 KiB strided byte-array fill and checksum, `WITNESS_BURST_ITERS`
and `WITNESS_BURST_ALLOC_BYTES`) and reports the worst burst over the median burst. A faster CPU
shrinks the median and the worst together, so the ratio does not move: the reading cannot encode
which machine ran it, only how evenly this process got the processor while it ran. A machine that
is contended for preempts one burst in the middle of that burst, which lengthens the tail without
moving the median, and heavy oversubscription moves both -- which is why the printed line carries
the raw numbers next to the ratio, `median 4.636 ms worst 28.814 ms`, and a second, weaker signal,
`cpu ratio`, the wall clock over `time.process_time()`. The reading costs about 70 ms and is
finished before the run discovers a single test, so it describes the machine at the moment the tier
starts and not the tier's own children -- which is limit two below, stated from the logs rather than
from a model. A sampling run cut short by its own 0.30 s deadline says so: `tests/harness.py:359` builds
the shape `N of 40 bursts cut at the 0.30s deadline` for a `truncated` reading, and
`LoadWitnessTest.test_the_witness_measures_a_bounded_deterministic_workload` asserts that sentence
appears whenever a train does come back truncated. No run logged under `cache/tmp` was cut short -- every
witness line this page quotes measured its full 40 bursts, the slowest wall cost among them 237.5 ms
against the 300 ms ceiling -- so this page has no printed example of the truncation line and claims
none. A run that measured nothing records nothing: `record_tier` refuses the tier rather than
defaulting the missing reading to a clean 1.0, which would be a claim that the machine was quiet, and
what it prints is

```
  tiers: default not recorded, this run measured no load witness, so its 41.05s has no stated condition
    harness.load_witness() returned nothing; the guard and the exit code are unchanged
```

That pair is what `cache/tmp/p14_negprobe_missing.txt` printed when `harness.load_witness` was patched to
return nothing in memory, and the `41.05s` is the seconds figure that probe handed to `record_tier`
rather than a run this page claims finished. The witness reads no process list, no environment
variable, no CPU count and no directory
listing; `test_the_witness_itself_is_bounded_and_reads_no_environment` asserts that
`load_witness` touches none of `os.environ`, `subprocess`, `cpu_count`, `getloadavg`, `os.listdir`
or `platform.uname` and holds its 0.30 s cost ceiling,
and `test_the_guard_and_the_exit_codes_are_untouched` asserts the same for the 45 s guard, the
`FULL_BUDGET_S` figure and all five exit codes, so a
later phase cannot quietly turn the explanation into an excuse.

The band is measured, not chosen. Ten quiet-band readings are logged under `cache/tmp`: four
no-competitor
ladder shots at 1.04, 1.09, 1.37 and 1.09x (`p14_ladder.txt`) and four tier runs on a desktop with
the team's tool calls running at 1.01, 1.04, 1.05 and 1.06x (`p14_quick.txt`, `p14_full.txt`,
`p14_q1.txt`, `p14_q2.txt`), plus two tier runs that stopped at the guard at 1.07 and 1.04x
(`p14_final_quiet.txt`, `p14_final_quiet2.txt`). None exceeded 1.37x. `WITNESS_QUIET_STALL` is set at 1.60x, which is
above every quiet reading dev4 measured and below the 1.75x of the six-competitor stop and the
6.22x of the sixteen-competitor
probe. Two honest limits come with that. First, the ladder is not monotone in this statistic: two,
four and eight short-lived competitors read 1.75/1.21, 1.51/1.60 and 1.27/1.30x, while their median
burst time rose from 1.72 to 2.6 ms -- the second four-competitor shot lands on 1.60x exactly and the
band calls it inside, so a machine carrying an even load is under-reported by the shape of the
statistic rather than by luck -- `stall` catches sporadic preemption and heavy
oversubscription, and it **under**reports a load that is spread evenly enough that no burst is
interrupted, which is why the median is printed beside it and why the band is a label rather than a
gate. That is also why the six-competitor tier run separated at all: the load that stopped it was
sporadic child-process preemption, the shape this statistic does see. Second, one sample describes
the start of a run, and dev4 measured the consequence instead of asserting it: the two stopped runs
named above read 1.07x and 1.04x, inside the band, and still cost 45.26 s and 46.46 s, with the twelve
suites they had completed inflated from 31.27 s in the finished 1.06x run to 33.70 s and 38.90 s. A
machine that goes busy halfway through a run shows up in the tier seconds and not in the witness. A
second sample near the end of the run would close that gap; this phase did not build one, because a
second number is new gate output and the ruling charges the witness with explaining a measured second,
not producing one, so dev4 reports the hole rather than shipping an unproven measure to fill it. Both
limits are stated instead of tuned. Neither can turn a machine that was already contended when the
sample was taken into a quiet reading, and no figure in this page is divided by a band label; what limit
two does mean is that a machine which becomes busy later prints a quiet band above its own stop, and
that sentence is in the run's output next to the number.

Breaking the link is measured, not asserted. `cache/tmp/p14_negprobe_tier.py` runs the real
`--quick` tier with `harness.load_witness` replaced by a function that returns nothing, and the run
prints both halves of the refusal and writes no ledger at all:

```
  load witness missing (a tier run records nothing without one: its seconds have no condition)
  TOTAL 752 pass, 3 fail, 2 error, 13 skip (0 blocked) in 35.58s of the 45s budget
  tiers: quick not recorded, this run measured no load witness, so its 35.58s has no stated condition
```

Five of the seven `LoadWitnessTest` cases go red on that break (`AssertionError: unexpectedly None`,
`None is not an instance of <class 'dict'> : the witness has to be readable or the tier is refused`,
two `TypeError: 'NoneType' object is not subscriptable`, and the ledger case's `False is not true`),
which is the exit 1 of that probe; the two cases that stay green are the ones asserting the refusal
itself. Restoring the link returns the suite to green. The same two breaks applied in memory to the
module object print `Ran 7 tests in 0.003s FAILED (failures=3, errors=2)` for the missing reading and
`Ran 7 tests in 0.012s FAILED (failures=2)` for a fake clean `1.00` one, and the tree level break --
deleting the `witness=witness,` argument at `tests/selftest.py:1053` -- turned exactly one rule red,
`LoadWitnessWiringTest.test_the_record_carries_the_witness_and_refuses_without_one`, which reported
`'witness' not found in {'budget_s'}` (`Ran 37 tests in 0.582s FAILED (failures=1)`), and the pair of
suites came back `Ran 44 tests in 0.977s OK` when the line went back.

The summary itself prints the three tier numbers and the distance between them, case by
case, from `cache/selftest/tier_ledger.json`: every unfiltered run that finishes records
its own measured seconds per case and its witness, and the `tiers` block lists which cases this run did not
measure together with the seconds the other tier spends on them. A case no recorded run has
measured prints as `unmeasured`, never as zero (contract 9.5), and a record that finished without a
witness prints `load witness not recorded with this run (it predates contract 10.30)` rather than a
ratio it did not measure. On the tree above, from the ledger
blocks the recorded runs printed -- and note the state of that ledger when this page was written:
`quick 35.29 s at 1.01x` and `full 66.22 s at 1.04x` records survive, and `default` reads `unmeasured
(no recorded run of this tier ...)` because the last two runs of this tree stopped at the guard, so every
`default` figure below is quoted from the `2026-11-30T14:33:59Z` block those stopped runs themselves
printed rather than from a row the file still holds:

* `--full` over the delivered run: **7 extra cases, 17.95 s of case time, 23.42 s of wall clock**
  against the 42.80 s default record, and the `--full` run's own per-case lines give the seven as
  `RealAssetTest.test_other_tiers_load`
  0.13 s, `TierSweepTest` 0.20 s (all four tiers loaded and framed through one live CLI session)
  and five `test_cli_vram_pressure` cases: `FullSelectionPressureTest` 10.63 s,
  `FullSelectionEvictionTest` 2.91 s, `EvictionChurnSurvivalTest` 2.87 s, and both
  `UnboundedCacheControlTest` cases (1.21 s and a 0.00 s assertion). The delivered run reads the
  same seven from the ledger as **7 extra cases, 17.31 s of case time** (0.14 / 0.19 / 9.87 / 3.02 /
  2.85 / 1.25 / 0.00), because its `full` row is the earlier 13:34:53Z record. The 0.64 s difference
  between the two totals is the select-all pressure case costing more on the later run, not extra
  coverage: the gap is the sum of the
  seven, so a run that spends longer on the select-all case prints a longer gap. `--full` adds
  coverage, it does not deepen an assertion: no default case gets a weaker body when `--full`
  is off. Both of these records now carry a witness (1.06x and 1.04x); the phase 13 pair this
  paragraph quoted did not, because the witness did not exist yet.
* the delivered run over `--quick`: **18 extra cases and 5.86 s of case time, 7.51 s of wall
  clock** for the current ledger pair (35.29 s quick against the 42.80 s default record, as the
  run prints it; the wall clock
  is the noisier of the two numbers, because it also carries the Qt children, and the case-time
  figure is the one that adds up). The 18 are all the shipped asset tier: `RealAssetTest`,
  `FallbackParityTest`, the
  `GuiLinkageTest` window and `TightBudgetPressureTest`. That is what exit code 4 is for. The
  `--quick` run's own block lists the 13 cases it skipped and what each costs in the default
  tier: 5 of them are real default-tier cases worth 3.31 s (the 2.03 s `GuiLinkageTest` window case
  and the four `TightBudgetPressureTest` cases), and the other 8 are `--full` cases the
  default tier skips too, so they print as `no recorded default run measures it either` instead
  of being handed seconds.

The slices that bind are the contract 10.8 re-cut taken on the merged `d1c86f9` tree, which 10.26
restates as the ruling: core 4 s, render 4 s, ui 11 s, cli 20 s, static 3 s and steps 3 s, summing
to the 45 s the default tier guards, and the numbers below are quoted against them. The older
phase 8 line in the same section (ui 16 s, cli 16 s, steps 2 s) is marked superseded there and
spends nothing here. `test_cli_vram_pressure` is not a separate line: its
default cases are inside the cli figure.

Every dev4 suite is green and no self test row is blocked: no contract member this run depends on
is still owed. The seven default skips are all tier gates, none is an asset gap or a sibling's
debt. The recorded default run measured 42.80 s against the 45 s guard at 1.06x, and both runs that
finished read 775 pass / 0 fail / 0 error / 7 skip (0 blocked) with exit 0. The ui gain
phase 9 brought is still there and is still dev3's accounting, not a dev4 improvement: `3b2033a`
pre-starts the
shared child processes for the unittest runner as well as for `main()`, which is what took the ui
pair from the 17.39 s this page used to record to 9.45 to 9.58 s here, and the two `test_ui_app`
failures this page used to carry (the 4.3 and 4.6 dev3 assertions) are green cases now, 75 pass and
0 fail where the phase 8 record had 64 pass and 2 fail. The 44.99 s run, the nine 43.05 to 45.66 s
runs and the 45.08 s budget abort stay in the ledger above as the history of the phase 8 tree; they
are not the delivered number on this one.
One of those nine, the 44.31 s run, carried a `test_static_rules` matrix failure of dev4's own:
the README rows had not yet been regenerated from the map after a case moved. That is why the
requirement matrix above was regenerated from the guard's own helpers (`REQUIREMENT_MAP`,
`_matrix_row` and `_status_cell`) rather than retyped by hand, and the same is true of the two rows
this phase moved from in flight to proven. A run whose `ATREEVIEWER_ASSETS`
points at an empty directory still passes every row it can (`--suite static`: 55 rules
across `test_static_checks` and `test_static_rules`, 60 rows with the five step rows, 0 fail)
and exits **4**, naming the missing tiers and both ways forward, which is the
negative case `AssetGateTest` proves from the outside.

Per suite, from the recorded 42.80 s delivered run (the ledger's `default` entry timestamped
`2026-11-30T14:33:59Z`, witness 1.06x -- dev4's local `default` row read `unmeasured` again by the time
this page was finished, which is the block above rather than a claim that the ledger holds a number for
you), beside the same suite timers from the 156.40 s sixteen-competitor probe (witness 6.22x), against
the contract 10.8 slices the section re-cut at merged `d1c86f9` sets and 10.26
ratifies (core 4 s, render 4 s, ui 11 s, cli 20 s, static 3 s, steps 3 s):

| suite | items | ms, quiet | ms, loaded | slice |
|-------|-------|-----------|------------|-------|
| `test_cli_end_to_end` (dev4) | 96 pass, 2 skip | 17426 | 128733 | cli 20 s |
| `test_cli_empty_session` (dev4) | 20 pass | 2761 | 2863 | cli 20 s |
| `test_cli_vram_pressure` (dev4) | 7 pass, 5 skip | 1650 | 1701 | cli 20 s |
| `test_static_rules` (dev4) | 37 pass | 452 | 434 | static 3 s |
| `test_static_checks` (dev4) | 18 pass | 2221 | 2290 | static 3 s |
| `test_format_synthetic` (dev4) | 31 pass | 75 | 85 | core 4 s |
| `test_core_format` (dev1) | 129 pass | 2252 | 2386 | core 4 s |
| `test_material_columns` (dev1) | 8 pass | 1121 | 1140 | core 4 s |
| `test_channels_synthetic` (dev1) | 27 pass | 125 | 309 | core 4 s |
| `test_render_channels` (dev2) | 81 pass | 1500 | 1517 | render 4 s |
| `test_render_debug` (dev2) | 45 pass | 1363 | 1380 | render 4 s |
| `test_render_voxel` (dev2) | 29 pass | 326 | 344 | render 4 s |
| `test_ui_app` (dev3) | 75 pass | 5888 | 6246 | ui 11 s |
| `test_ui_docks` (dev3) | 167 pass | 3689 | 3681 | ui 11 s |
| steps, the four assets and the JSON demo | 5 pass | 1668 | 1752 | steps 3 s |

Two item counts moved since this table last ran, and both are dev4's own phase 14 cases rather than
measurement noise: `test_cli_end_to_end` 89 to 96 pass is the seven `LoadWitnessTest` cases and
`test_static_rules` 32 to 37 is the five `LoadWitnessWiringTest` rules. No sibling suite changed
count on this tree, and the seconds every sibling row reports moved by 0 to 5% between the two
columns above while `test_cli_end_to_end` moved by 7.4x, because the loaded column is the column
where the Qt and CLI child processes stop getting a core.

Three of the six runs stopped at the guard, so their suite timers are a prefix of the tier and not the
tier, and the prefix is where this phase's negative finding lives. Grouped the same way, the 45.86 s stop
at a 1.75x reading had spent core 4.63 of 4 s, render 3.72 of 4 s, static 3.88 of 3 s and the dev4 cli
trio 26.20 of 20 s before `test_ui_app` was cut off; the 45.26 s stop at a 1.07x reading had core 4.74 of
4 s, render 3.74 of 4 s, static 3.57 of 3 s, the trio 21.65 of 20 s and `test_ui_app` complete at 6.66 s,
with `test_ui_docks` cut off; the 46.46 s stop at a 1.04x reading had core 5.02 of 4 s, render 3.96 of
4 s, static 4.51 of 3 s and the trio 25.41 of 20 s, cut off inside `test_ui_app`. The last two are the
finding: the twelve suites all three of those runs and the finished 42.80 s run above measured -- every
row of that table except `test_ui_app`, `test_ui_docks` and the steps row -- cost 31.27 s in the finished
run, 33.70 s in the 1.07x stop and 38.90 s in the 1.04x stop, and the individual rows moved the same way
(`test_cli_end_to_end` 17426 ms to 20826 ms, `test_static_checks` 2221 to 3663, `test_core_format` 2252
to 3068). A quiet-band reading therefore does not promise a finish, which limit two of [The load
witness](#the-load-witness) states from these logs instead of from a model of the machine.

Against those slices, using that
section's own grouping, quiet first and the 6.22x probe in brackets: core 3.57 of 4 s (3.92), render
3.19 of 4 s (3.24), ui 9.58 of 11 s (9.93), the dev4 cli trio 21.84 of 20 s (133.30), static 2.67 of
3 s (2.72) and steps 1.67 of 3 s (1.75). The tightest slice after this change is the dev4 cli trio,
as it was before it: five of six groups fit the recorded run and the trio
does not, so dev4 reports it instead of arguing about it: the trio is over its 20 s in both finished
runs of this tree (21.07 and 21.84 s, against 20.25 to 22.53 s across the six finished phase 13 runs)
and reads 133.30 s of its 20 s in the 6.22x probe. Core and static were past their cuts in all three
stopped runs named in the paragraph above (core 4.63, 4.74 and 5.02 of 4 s; static 3.88, 3.57 and 4.51 of
3 s), which is what a prefix of a run on a contended machine looks like. The same trio measured 17.16 to 18.37 s across the six phase 10 runs this page recorded,
`test_cli_end_to_end` is 17426 ms in the recorded run and 16683 to 17426 ms across
the two finished runs of this tree where the ruling records 11252 ms, and the two suites phase 8 added read 2761
and 1650 ms here against 2555 to 2712 and 1452 to 1729 ms there. 504 ms of that is dev4's own new
cases and nothing else (485.7 ms of `LoadWitnessTest` inside the cli trio, 18.3 ms of
`LoadWitnessWiringTest` inside static, both from the recorded run); the rest is child-process cost
on a desktop running the team's own tools, the same cost contract 10.28 names and the phase 13
record of this table reports. None of it is new cli product work -- `atreeviewer/**` is untouched in
this phase -- the group is dev4's
own, and contract 10.8's rule sends it to the trims named below rather than to another slice re-cut.
This phase took no seconds out of it and asked for none.
The cli figure the ruling charges is the sum of the suite timers, not the wall clock,
because the wall clock also carries interpreter start and synthetic asset preparation.

Requirement 8.2 asks for the default self test under 60 s. The worst default run dev4 measured on this tree
at the shipped guard is the 46.46 s one that stopped -- the three stopped runs cost 45.26, 45.86 and 46.46 s
and each exited 3 with no case failed -- so **13.54 s of margin** even there, and the two
finished runs land at 41.73 s and 42.80 s, i.e. 17.20 to 18.27 s of margin under the
requirement and 2.20 to 3.27 s inside the contract 10.8 guard. The 156.40 s probe is not a counterexample to
that requirement: it is only reachable by raising the guard, which is why its own tier line prints
`under a raised --budget 180.00 rather than the tier guard 45`. On contract 10.29's quiet runs of the
pre-witness tree (37.07 to 39.02 s, the leader's measurements) the same requirement leaves 20.98 to 22.93
s. `--full` runs against its own 120 s budget and is quoted in the tier table above at 66.22 s, which is
above requirement 8.2's 60 s and is not the number 8.2 asks about: 8.2 and 10.16 both sign off on the
default invocation.
Contract 10.8's rule for a member is unchanged: the group that grows past its figure trims setup and
child process cost, not assertions, and says so in the report, and nobody spends the freed seconds
on more child processes.

The measured cost of a frame is this machine's, not the tier's, and it was last re-probed on the
phase 10 tree (`33f02c7`), so the probe figures in the first half of this paragraph are that
tree's -- dev4 did not re-probe them for this pass and says so rather than passing them off as
measured on `7ab3437`. They are: an idle CLI child costs 0.17 s to start, and the **first `render` command in a fresh child
costs 1.95 to 3.08 s**, because that command is where the device and the renderer are built (2144 ms
for a 1280x800 png and 1952 ms for a 96x64 png in one pair of probes, 3078 ms for a 1280x800 png in
another). The draw inside that command is 69 to 72 ms at either size; a *later* 1280x800 `render`
costs 65 to 75 ms of command time and 0.25 to 0.29 ms of draw, and a later 96x64 one 2.1 to 2.4 ms.
In process, a cold `get_device()` measures 2.60 s, a warm one 0.0000 s, and a
`HeadlessController()` built before any frame 0.068 s with no device at all, while the first
`render_to_target(1280, 800)` on that warm device costs 0.482 s and the second 0.056 s. A synthetic
`load` costs 10 ms. So the cost
driver is the device, not the pixels, and the seconds phase 8 added are the frames the product
started painting. The measured deltas, case by case, from the recorded 42.80 s run (the phase 13
figures this paragraph quoted are kept where they differ, labelled as that record's): dev4's own
`GuiLinkageTest.test_offscreen_window_starts_loads_and_closes` is still bimodal -- 704 ms in one
phase 13 finished run and 1963 to 2192 ms in the other five -- while both finished runs of this tree
land in the slow mode at 1994.4 and 2025.1 ms, because the offscreen window now paints at
startup and the case
only pays the frame when it lands inside its own wait; the four
live window cases in dev3's `TestProcessExitCodes` are no longer where the ui pair spends its time,
because `3b2033a` pre-starts their shared children and each of the four reads 0.0 to 0.2 ms in the
recorded run, while the heaviest `test_ui_app` case is
`TestAsyncLoad.test_a_real_asset_loads_without_the_ui_thread_waiting_for_it` at 722.9 ms, 682.0 ms in
the other finished run (that
presentation is exactly what phase 9 pinned those two dev3 cases on), and `test_cli_empty_session`
is 2761 ms of evidence: three in-process controllers and one live CLI child, all drawing the empty
frame through
the single device the process caches.

Contract 10.8 says the owner trims setup and child process cost rather than assertions, so
the candidates are named and measured. Two are in dev4's own files and one belongs to dev2:

* `GuiLinkageTest.test_present_application_shell_starts_and_closes` (1895.0 ms in the recorded run,
  1853.4 ms in the phase 13 one, 1853 to 2147 ms across that round's six finished runs) and
  `GuiLinkageTest.test_exit_after_bounds_the_live_shell` (1889.3 ms, 1851 to 2884 ms across those
  six) each launch a
  real Qt
  child. Merging them into one child that answers both questions saves about 1.9 s, and the
  file is dev4's; dev4 did not take it, because those two cases are two independent live
  launches of the shell and of its exit code, and collapsing them is a pooling ruling the owner
  of 10.8 should make rather than one dev4 assumes at delivery. Contract 10.30 made that ruling:
  refused, that 1.9 s stays bought;
* `RealAssetTest.test_selection_of_real_nodes_renders` (1686.4 ms in the recorded run, 1667.0 ms in
  the other finished run, 1624.0 ms in the phase 13 record) is the first case to select
  shipped asset nodes in a live child, and it is the whole of the row 4.2 evidence, in a dev4
  file. Cutting it would be cutting an assertion, which 10.8 does not allow;
* the 1.15 s per-process device initialisation (the phase 10 probe above) is dev2's `get_device`
  path. A device pool shared
  across processes is not available, so the only lever there is fewer painting processes, which
  is the same argument as the first bullet.

What dev4 already did for the clock is move the requirement map guard out of the cli tier
into `test_static_rules`, and fold the two `EnvelopeTest` children that used to answer the
state verbs and the reply envelope into the empty-session wire conversation, which is why
`test_cli_end_to_end` measured 11964 ms in the fastest run of the phase 9 round and 13139 ms in the
fastest of the six phase 10 runs this page recorded, for a suite that has not changed since, while
the six finished phase 13 runs read 15781 to 18079 ms and the two finished runs of this tree read
16683 and 17426 ms (the phase 9 figure is this page's record of that round, whose logs are
no longer under cache/ and were not re-taken; the 13139 ms is from the 36.12 s phase 10 run, which
is still on disk); the
folded conversation still answers twenty nine replies rather than
the six it replaced, so the saving is process cost and not coverage. The guard pays 0.45 s
(452 ms in `test_static_rules`, 37 rules, 454 ms in the other finished run of this tree,
384 to 457 ms across the six phase 13 runs, against 331 to 348 ms across the six phase 10 runs
dev4 logged with the same file) instead of the 0.7 s of cli
time the guard used to cost, because the guard parses each source once and walks each function
body instead of reparsing it per assertion, and because the class and decorator lookups are
memoised per file. The five new `LoadWitnessWiringTest` rules cost 18.3 ms of that 452 ms. The suites are pooled anyway: a fresh CLI child costs
0.17 s and its first frame 1.95 to 3.08 s (the phase 10 probe quoted above, not re-taken here), and
the new suite keeps its whole live conversation in one child.
Every GUI child sets `ATREEVIEWER_GUI_EXIT_AFTER_MS` and waits
at most 15 s, which is contract 10.7's rule against a hung subprocess. The exit codes,
including the `4` for a run with no shipped asset evidence and the `3` for a run that stops
at its guard, are in the table above; the four stopped phase 13 runs (46.33, 46.41, 48.11
and 49.58 s) and the 45.86 s stop of this tree are live witnesses of the `3`, each printing
`the budget was exceeded, this run fails`
and `tiers: default not recorded, this run stopped at the 45s budget, so its case list is a prefix
of the tier rather than the tier`, with no case failed.

What `--full` buys, item by item, with the seconds it measured (the same seven rows the `--full`
run's own ledger block lists as the cases the delivered tier does not measure, with the seconds
its own per-case lines print -- the seconds below are the 66.22 s `--full` run of this tree, which
printed 0.13 / 0.20 / 10.63 / 2.91 / 2.87 / 1.21 / 0.00 s for the seven, and the evidence each case
names it collected is the phase 13 `--full` record's, because this phase did not re-open those
notes):
`test_other_tiers_load` decodes A, B and C in process and compares instance, node and
cluster counts (0.14 s);
`TierSweepTest` loads all four tiers through the live CLI session, cross checks `info`
against `nodes` and draws a 128 px frame on each (0.19 s; measured loads 71.0, 64.2, 20.6
and 10.8 ms for A, B, C and D over 1237, 843, 639 and 167 clusters, coverage 0.04327,
0.03687, 0.05994 and 0.05652);
`FullSelectionPressureTest` selects all 2361 nodes of tier A on the shipped 1 GiB cache
budget, which today ends in a stated refusal at 1009.5 MiB live and 354
evictions, then proves the session still draws (9.87 s, of which the pressuring frame itself is
9.08 s, recovering to 0.05232 coverage over 421 uploads); `FullSelectionEvictionTest` selects
all 291 nodes of tier D under a 2 MiB ceiling and asserts the eviction counters and the
gradient after the clear (3.02 s, 291 uploads, 290 evictions, 900.5 MiB retired, the pressuring
frame covering 0.07092);
`EvictionChurnSurvivalTest` rotates 24 node windows over
12 frames under a 256 KiB ceiling (2.85 s, 288 uploads, 287 evictions and 911.5 MiB retired in
that run, no refusal, the child exiting 0); `UnboundedCacheControlTest` is the negative control in two parts, a
cache with `ATREEVIEWER_GPU_CACHE_BYTES=-1` that grows to 5.2 MiB over 8 entries and retires
nothing, and a repeat of the same unchanged selection that is served from those entries
(`geometry_cache_hits` 16 against 8 uploads), together 1.26 s (1253.4 and 3.6 ms). The name therefore means "the
expensive tiers", not "deeper assertions", and the delivered default run keeps every claim it
makes provable inside its guard: the select-all eviction case stays in `--full` because its
2.91 s would take dev4's cli trio from the recorded 21.84 s to 24.75 s against the 20 s
allocation that same run already spends, and the
default tier keeps `TightBudgetPressureTest`, which asserts the same three things (nonzero
`geometry_evictions` and `geometry_evicted_bytes`, a correct frame, and the gradient after the
selection is cleared) over 8 nodes at a 4 MiB ceiling and accounts for 1.28 s of the
pressure suite's 1.65 s in the recorded default run (1225.8, 25.4, 8.8 and 20.4 ms of case
time; the same four are 1.26 s of a 1.63 s suite in the other finished run of this tree, and the
phase 13 suite stood between 1.64 s and 1.76 s in all six finished runs). `--quick` never reads the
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
* no delivered tier second is written without the load witness that states the machine condition it
  was measured under, and the witness never scales, replaces or vetoes a second: the guard, the exit
  codes and the case bodies are pinned against that by `LoadWitnessWiringTest`, and a tier whose
  witness is missing is refused rather than defaulted to a quiet 1.0 (contract 10.30, section
  [The load witness](#the-load-witness));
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
  parsed tree of each module so the whole 37 rule suite stays inside 0.46 s (the recorded run).

`tests/test_static_rules.py` is a second static suite: it reads the requirement map,
the CLI grammar, the acceptance tool, the self test's own wiring and this README with `ast` and text,
and never
imports a test module, starts a child process or opens a GPU, so it runs in all
three tiers for 0.43 to 0.46 s (452 ms in the recorded default run, 454 ms in the other finished run
of this tree and 434 ms even under the 6.22x witness, against the 331 to 348 ms the
same file cost across the nine phase 8 and phase 10 runs still logged under cache/). Half of it enforces contract 10.21 (every numbered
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
the ruling names (`EmptySessionFrameRuleTest`, seven rules). Phase 14 added the wiring half of
contract 10.30 (`LoadWitnessWiringTest`, five rules): the witness is sampled before the run reports
or discovers anything, `record_tier` is called with it and refuses a tier without one, the printed
tier line names both the witness and the guard the record actually ran under, `load_witness` reads
no environment and no process table and holds its 0.30 s ceiling, and the 45 s guard, the 120 s
`--full` guard, the five exit codes and the `budget.exceeded()` call the refusal runs through are
still the shipped ones.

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
  93 ms window must deliver 7 of at most 9 ticks. Two of the eight pre-phase-8 default runs failed
  exactly there (`FAIL 598.4` with "window 93.4 ms, 6 ticks inside
  (expected ~9), 3 after" and `FAIL 473.8` with "window 91.6 ms, 6 ticks inside"), while
  `python -m tests.selftest --suite test_ui_app` passed four runs out of four. On this tree it
  passed both finished default runs (75 pass / 0 fail in `test_ui_app` in
  each, 682.0 and 722.9 ms), the 35.29 s
  `--quick` run (757 pass, 0 fail, 13 skip, 720.8 ms) and the 66.22 s `--full` run (782 pass,
  0 fail, 0 skip, 957.7 ms), and it passed under the 6.22x witness at 773.0 ms, so this is now a
  named risk rather than an observed failure. The 45.86 s and 46.46 s stops never reached a
  `test_ui_app` summary, because the guard fired while that suite was in flight, and the 45.26 s stop did
  finish it, at 6663 ms with 75 pass and 0 fail. The dropped ticks are GIL scheduling while the controller's decode thread runs,
  and the number of chances to drop one grows with the window, so a fixed tolerance of two
  cannot hold at every decode time. dev4 does not edit this file; the numbers are for dev3.
* `tests/test_ui_docks.py` (owner dev3) does not carry an intermittent case any more, and this
  page retires the one it used to report:
  `TestHudReadoutMask.test_the_band_covers_the_ink_the_readout_actually_paints` counted accent
  pixels inside the readout band of an offscreen `host.grab()`, and in one of the four default runs
  taken for the phase 10 page the grab came back with none, so the case printed
  `AssertionError: 0 not greater than 40 : nothing was printed where the readout should be` in
  11.5 ms. Contract 10.26 dispatched a deterministic paint and dev3 delivered it in `c95dff5`,
  merged as `b8101e0`: the case now builds its own picture through the suite's `_painted` helper
  with its fixture taking `pumps=0`, so no event loop turn sits between the readout being set and
  the pixels being counted, and `TestHudReadoutMask` reports the suite green. On this tree the
  case printed PASS in both finished default runs of this tree, in `--quick` and in `--full` (14.3 to
  21.0 ms each) and under the 6.22x witness (15.0 ms), and `test_ui_docks` reports 167 pass / 0 fail
  / 0 error in each of those five; in the 45.86 s and 46.46 s stops it never ran, because the
  guard fired inside `test_ui_app`, the suite ahead of it, and in the 45.26 s stop it was the suite the
  guard fired in, so none of the three printed a ui_docks summary. What 10.28 records in its place is a property, not
  a defect: the module's own `TIME_BUDGET_S` self gate is now 3.8 s and is contention-sensitive, so
  a delivered-tier timing read off a busy machine describes the machine, which is the reading the
  run block above carries -- and the contract 10.30 witness is what states, in that run's own
  output, which machine a set of seconds describes.
* Phase 9 closed the dev3 items phase 8 dispatched. The two `tests/test_ui_app.py` cases that used
  to fail in every tier -- `TestCanvasLifetimeProbe.test_offscreen_launch_with_canvas_exits_clean`
  and `TestRealAssetLaunch.test_an_untouched_window_reads_as_an_empty_session` -- now pin the
  windowed posture (a presented gradient frame, `frame_source() == "render_to_target"`, single
  settled, debt and unmet values) instead of the status hint the refusal used to print, and the
  `self.probe_ok` attribute error that turned tolerated rendercanvas exit noise into three `--full`
  errors is replaced by a pure `_exit_noise_findings` helper that `TestExitNoiseClassifier` feeds
  with child output on purpose -- the shape contract 10.23 requires of a branch that tolerates.
  `tests/test_ui_docks.py` asserts the same gradient endpoints (the renderer's top colour on row 0
  and its bottom colour on the last row) rather than describing an undrawn viewport, so the
  stale-prose note this page carried is retired with it.
* `tools/visual_acceptance.py` no longer gates a defect. Contract 10.25 excludes the HUD frame-time
  row from the pixel comparison, and `tools/pixel_baseline/01_empty_viewport.png` has been
  re-recorded against the gradient frame. `python tools/visual_acceptance.py --out cache/va_dev4_main`
  on this tree is a full real-window run with no offscreen flag involved, and it printed
  `shots 48 ok / 0 failed / 0 blocked, steps missing 0, checks failed 0, 30.1 s of 55.0 s, exit 0`
  with `baseline compare: 4 compared, 0 drifted or errored, 0 with no archive`; the
  `01_empty_viewport` comparison itself reads `mean_abs 0.000 of 0.5, shifted 0.000% of 0.200%,
  2693982 px`, with `frame-time row [2014, 15, 2240, 48] excluded: 7458 px of 2701440 (0.2761%)`.
  The empty session is also stated, not merely drawn: the manifest carries
  `empty_window.status_bar == "no asset loaded - use File > Load atree, or drop an .atree file here"`
  on a 1280x800 window at device pixel ratio 1.75, and `empty_viewport_gradient.state == "gradient"`
  with empty `waiting_on` and `reason` across the three readbacks at 1280x800, 760x520 and 1040x700
  (presented over requests 1/1, 2/2, 3/3), which is requirement 4.3 and contract 10.22 on the same
  pixels the shipped window produced.
* The delivered tier is reported with its six runs rather than with the comfortable ones: the two
  that finished measured 41.73 and 42.80 s against the 45 s contract
  10.8 guard, 775 pass / 0 fail / 0 error / 7 skip (0 blocked) each and exit 0 each, at load witness
  1.05x and 1.06x; three runs stopped at the guard, at 45.26, 45.86 and 46.46 s, each exiting 3 with
  no failed case and its tier refused, at witnesses 1.75x, 1.07x and 1.04x; and one `--budget 180`
  probe finished at 156.40 s at 6.22x and exited 1 with four child-process cases lost. That mix is the
  finding of the phase rather than a nuisance to average away: the stop the witness called loaded is
  exactly the case the brief asked to be distinguishable from a tree regression, and the two stops it
  called quiet are the limit the section above states from those logs rather than from a model.
  The phase 13 record this page carried -- six finished runs at 40.72,
  41.05, 42.17, 43.55, 44.06 and 44.91 s (763 pass / 0 fail / 0 error / 7 skip each) and four stops
  at 46.33, 46.41, 48.11 and 49.58 s, each exiting 3 with its tier refused -- was taken before any
  run stated its condition, and stays that tree's history. Contract 10.29 records the pre-witness tree at
  37.07 to 39.02 s with nothing
  else on the machine and contract 10.30 records one loaded run of it at 45.77 s; the 42.80 s record this
  page quotes -- the `2026-11-30T14:33:59Z` ledger entry, since dropped again by the two final stops -- is
  3.78 to 5.73 s above the leader's
  quiet range -- 2.71 to 5.73 s across both finished runs -- and 2.97 s below his unraised loaded one, this page calls the difference the load it
  measured rather than a regression in the tree, and the 1.06x beside the number is what makes that
  claim checkable instead of merely asserted. It is also why the static pair alone reads 3.88 s
  against its 3 s slice in the 1.75x run. In the recorded run five of six
  groups fit their slice (core 3.57 of 4 s, render 3.19 of 4 s, ui 9.58 of 11 s, static 2.67 of
  3 s, steps 1.67 of 3 s) and dev4's own cli trio does not (21.84 of 20 s, 21.07 in the other
  finished run, 133.30 at the 6.22x witness), where the phase 8
  record was over on two of them (ui
  17.39 s of 16, cli 17.54 to 17.96 s of 16). The history still matters: the nine phase 8 default
  runs measured 43.05, 44.31, 44.67, 44.95, 44.99, 45.08, 45.20, 45.51 and 45.66 s, four of them
  over the guard, and all four were honest -- the 45.08 s run printed
  `BUDGET EXCEEDED: selftest budget 45.0s exceeded while running suite test_ui_docks`, never ran
  that suite, exited 3 and refused to record its tier; the 45.20 s and 45.51 s runs printed every
  case and then `the budget was exceeded, this run fails` with `tiers: default not recorded`; the
  45.66 s run was the pre-fix `steps demo` shape (`ReplyError: no reply to 'render 64 64 ...'
  within 0.6s`) that giving the demo child its own `DEMO_CHILD_BUDGET_S` removed. Requirement 8.2
  asked for under 60 s and every default run of this pass met it or was stopped by the narrower
  guard before 60 s -- the 45.86 s stop by 14.14 s and the worst finished run by 17.20 s, as the
  paragraph above works out; the open question is no longer which group grows past its figure
  next, because on this machine the cli trio already has -- and what phase 14 changed is that a
  reader can now tell, from the run's own output, how much of any of these seconds is the tree and
  how much is the desktop.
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
  memory left.` after 9.08 s, `stats` shows the shipped 1 GiB budget engaged (354 evictions
  at the refusal, 1009.5 MiB live against the 1024 MiB budget), and the same run prints the
  frame the session draws after the refusal at 0.05232 coverage over 421 uploads with the
  child alive. An earlier phase quoted 3.09 GB retired over
  67 entries for the same refusal; the suite does not print those two fields, so this page
  drops them rather than carrying a number it could not read off this tree. The bound limits the
  *cache*, not the allocations still in flight: the driver runs out while the cache is legally
  sitting on its ceiling after already retiring several times the ceiling on the way (the tier D
  eviction case in the same run retires 900.5 MiB against a 2 MiB budget),
  so eviction alone does not return the memory. For
  dev2, with numbers: `tests/test_cli_vram_pressure.FullSelectionPressureTest`.
* Byte budget and cross frame reuse interact in a way only dev2 can settle, so the probe
  states both halves as measured facts. With `ATREEVIEWER_GPU_CACHE_BYTES=-1` a repeated
  8 node selection of tier D is served from the cache: over three frames the counters end at
  `geometry_cache_hits` 16 against `geometry_uploads` 8, `geometry_cache_entries` 8,
  `geometry_evictions` 0 and 5504720 live bytes, which is what the `--full` run taken for this
  page prints. Under a 4 MiB ceiling the same shape of selection reports `geometry_cache_hits`
  0 and re-uploads every frame (48 uploads, 43 evictions, 3862784 bytes live over the three
  frames the run prints), although the same ceiling's eviction case ends a frame with
  5 entries and 3.7 MiB resident. Reuse appears to stop entirely once eviction starts instead of
  degrading to the resident subset. The pressure suite therefore asserts growth, bounds and
  survival under pressure and reuse only where the budget cannot interfere, so a future fix
  is not pinned to today's behaviour.
* Under a deliberately tight ceiling, eviction itself never kills the session: no route
  found so far produces exit 127 or a traceback on stderr. `select` of every node of a
  real asset at a 2 MiB budget answers, `stats` reports nonzero `geometry_evictions` and
  `geometry_evicted_bytes`, and the frames before and after are correct. The recorded `--full`
  run measured it directly: all 291 nodes of tier D under a 2 MiB ceiling drew 0.07092 of the
  frame with 291 uploads, 290 evictions and 900.5 MiB retired, and the frame after the clear is
  the gradient (`FullSelectionEvictionTest`, 3.02 s). The churn control rotates 24 node windows
  over 12 frames under a 256 KiB ceiling, 288 uploads and 287 evictions and 911.5 MiB retired
  without a single refusal, the child exiting 0 (`EvictionChurnSurvivalTest`, 2.85 s). The
  25.9 GB the suite header quotes for asset A (1574331 voxels and 1916340 triangles if nothing
  were ever retired) is a sizing, not a printed counter, so this page quotes the eviction bytes
  the run reports rather than restating it. Both are
  `--full` cases; the delivered default tier keeps `TightBudgetPressureTest`, which asserts
  the same three properties (nonzero `geometry_evictions` and `geometry_evicted_bytes`, a
  frame that really drew, and the gradient after the selection is cleared) over 8 nodes at a
  4 MiB ceiling. The remaining bound is
  dev2's: the cache cannot retire the entry the current frame is drawing, so a single
  cluster larger than the ceiling stays resident until the frame ends, which the same run
  printed as `1 entries / 4.2 MiB live` against a 2 MiB ceiling.

