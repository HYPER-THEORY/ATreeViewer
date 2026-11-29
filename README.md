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
never renders as a silent black. `vertex_color` picks `raw` or `semantic`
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

## Self test

```
python -m tests.selftest [--suite NAME] [--budget 45] [--full] [--quick]
                         [--refresh] [--no-demo] [--quiet] [--list] [--json PATH]
```

One command runs everything: synthetic asset generation, the container format
suite, the cross process CLI suite, the static repository checks, the sibling
suites present in the checkout and the end to end JSON demo. Output is a per item
timing table, a per suite summary, the subsystem table (which member the default
path really uses), the contract members still owed by each owner and the blocked
assertion list, plus the total against the default 45 second budget of contract 10.8
(60 s hard cap, `--budget` raises only the guard).

Measured on CPython 3.13.11, an NVIDIA RTX 4060 Laptop GPU through Vulkan and
offscreen Qt, with the four shipped assets present:

| invocation | items | wall clock |
|------------|-------|------------|
| `python -m tests.selftest` | 509 pass, 1 skip (0 blocked), 0 fail, 0 error | 34.5 s of the 45 s budget |
| `python -m tests.selftest --quick` | 496 pass, 3 skip (0 blocked), 0 fail, 0 error | 31.0 s of the 45 s budget |
| `python -m tests.selftest --full --budget 120` | 510 pass, 0 skip (0 blocked), 0 fail, 0 error | 32.8 s of the 120 s budget |

Every dev4 suite is green and no self test row is blocked: no contract member this
run depends on is still owed, including the `--exit-after` launch switch that used to
carry a BLOCKED skip naming dev4. The default skip is
`RealAssetTest.test_other_tiers_load`, which `--full` executes. Repeat runs of the
default invocation land between 32 and 36 s, the sibling suites being the variable
part, and one dev3 timing assertion fails in roughly one run of four (Known
limitations).

Per suite, from the default run above, against the contract 10.8 slices:

| suite | items | ms | slice |
|-------|-------|----|-------|
| `test_cli_end_to_end` (dev4) | 80 pass, 1 skip | 12885 | cli 12 s |
| `test_format_synthetic` (dev4) | 31 pass | 105 | cli 12 s |
| `test_static_checks` (dev4) | 16 pass | 1656 | static 2 s |
| `test_core_format` (dev1) | 121 pass | 2651 | core 8 s |
| `test_render_channels` (dev2) | 54 pass | 1316 | render 3 s |
| `test_render_debug` (dev2) | 43 pass | 1042 | render 3 s |
| `test_render_voxel` (dev2) | 11 pass | 91 | render 3 s |
| `test_ui_app` (dev3) | 54 pass | 10654 | ui 10 s |
| `test_ui_docks` (dev3) | 94 pass | 2358 | ui 10 s |
| steps, the four assets and the JSON demo | 5 pass | 1591 | steps 6 s |

That is 34.3 s of item time inside a 34.5 s wall clock, so the nine discovered suites
and the steps are all accounted for: the `steps` row times only the asset generation
and the demo, never the suites around it. Measured against the 10.8 allocation:
static 1.7 of 2 s, core 2.7 of 8 s, render 2.4 of 3 s and steps 1.6 of 6 s sit inside
their slices, while cli (13.0 s of 12) and ui (13.0 s of 10) are over theirs. The cli
surplus is the pooled child warming its first frames plus the two live Qt children
contract 5 now needs; the ui surplus is dev3's phase 4 growth, where a single
forwarding test (`test_the_forwarded_switches_build_the_window_they_describe`) costs
1.9 s. Together the two overruns already spend the 4 s of slack, so the next round on
either side is a slice re-allocation, not an assertion cut; dev4 trims session setup
cost (one warm child per pool user, a shared wgpu device), never assertions. The suite
is pooled anyway: a fresh CLI child costs 0.25 s and its first frame 1.4 to 2.1 s.
Every GUI child sets `ATREEVIEWER_GUI_EXIT_AFTER_MS` and waits at most 15 s, which is
contract 10.7's rule against a hung subprocess. Exit codes: `0` clean, `1` a test
failed, `2` the harness could not run, `3` the time budget was exceeded. `--full`
additionally decodes assets A, B and C; `--quick` never reads the shipped assets.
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
against `atreeviewer/cli/_fallback.py`, which is an independent decoder.

## Repository rules that tests enforce

* every text file is pure ASCII, checked byte by byte (`tools/check_ascii.py`);
* every module parses on Python 3.10 and avoids 3.11 plus library entries
  (`tools/check_py310.py`);
* `from __future__ import annotations` in every module;
* Qt is imported only under `atreeviewer/ui/`, in `atreeviewer/app.py` and in
  `tests/test_ui_*`; `atreeviewer/cli`, `atreeviewer/core` and `atreeviewer/render`
  are scanned and the test fails the rule is silent (`test_qt_only_in_ui_layer`);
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

