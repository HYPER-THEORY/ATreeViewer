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

Measured against the merged tree (contract sections 6 and 9), not against a plan:

| layer | state |
|-------|-------|
| container format reader, CLI, test harness, synthetic asset generator | complete and self tested |
| `atreeviewer.core` resource model (dev1) | merged, `load` reads through `AtreeResource` |
| `atreeviewer.render` wgpu renderer (dev2) | merged, `render` draws on the GPU and reads the pixels back |
| `atreeviewer.ui` Qt widgets (dev3) | merged, the offscreen smoke test drives `MainWindow` |
| `atreeviewer/app.py` application shell (dev3) | not landed, `python -m atreeviewer` says so and exits 3 |

Nothing in the CLI imports a sibling module eagerly: `atreeviewer/cli/**` resolves
`atreeviewer.core.resource`, `atreeviewer.core.camera`, `atreeviewer.render.channels`
and `atreeviewer.render.renderer` at call time and reports what it found in
`stats.backends`. The bundled reader and the CPU stub stay behind
`--fallback-reader` and `--stub-renderer` and never replace the default path
(`tests/test_cli_end_to_end.py` proves both directions).

Contract members other suites still owe this branch are probed live and printed by
the self test; the CLI refuses to fake them and blocks the affected assertion with
an owner and a section number instead of loosening it.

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
python -m atreeviewer                      # GUI, until dev3 lands app.py: notice, exit 3
python -m atreeviewer --info               # which backend each layer resolves to
python -m atreeviewer --cli --json-stdio   # the CLI facade, one JSON reply per line
python -m atreeviewer --cli --info         # same facade, one command from argv
python -m atreeviewer.cli --load assets/yoshino_cherry_01/Tree_Yoshino_Cherry_01_D.atree \
    --json-stdio
python -m atreeviewer.cli --command "load path/to/tree.atree" --command info
python -m tests.selftest                   # the whole self test, about 42 seconds
```

Paths may be quoted (`load "C:/some path/tree.atree"`) and several commands may
share one line separated by `;`. Backslashes are never treated as escapes, so
Windows paths need no doubling. Exit status: `0` every command succeeded, `1` at
least one reply was `ok:false`, `2` the session could not start (unreadable input,
bad argument), `3` the self test time budget was exceeded or the GUI shell is
missing.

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
renderer cannot honour the request instead of pretending it did.

`render` measures the frame it drew: the reply carries the RGBA block statistics
(coverage, per row endpoints of the `#bdc3c7` to `#2c3e50` background gradient,
foreground histogram) so a black or empty draw fails rather than passing. The
first frame in a process also pays the adapter and shader set-up, about 1.4 s.

A complete session, with the real replies from this checkout (data truncated):

```
$ python -m atreeviewer.cli --json-stdio
load cache/selftest/synth/default_lz4.atree
{"ok": true, "cmd": "load", "data": {"backend": "core", "channels": ["shade", ...], "nodes": 5, ...}, "ms": 16.5, "err": ""}
select 0
{"ok": true, "cmd": "select", "data": {"added": [0], "count": 1, "selected": [0]}, "ms": 0.0, "err": ""}
describe 0
{"ok": true, "cmd": "describe", "data": {"cluster": 7, "cluster_summary": {"kind": "voxel", "lod_error": 1.0, ...}, ...}, "ms": 0.3, "err": ""}
representations 0
{"ok": true, "cmd": "representations", "data": {"count": 1, "items": [{"cluster": 7, "default": true, "index": 0, ...}]}, "ms": 0.1, "err": ""}
pick
{"ok": true, "cmd": "pick", "data": {"changed": false, "cluster": 7, "kind": "voxel", "space": "assembly", ...}, "ms": 0.1, "err": ""}
channel vertex_normal
{"ok": true, "cmd": "channel", "data": {"available": ["shade", "vertex_normal", ...], "channel": "vertex_normal", ...}, "ms": 0.0, "err": ""}
render 64 64 shot.png
{"ok": true, "cmd": "render", "data": {"backend": "wgpu", "channel": "vertex_normal", "pixels": {"coverage": 0.1042, ...}, "renderer": "ViewerRenderer", ...}, "ms": 1424.6, "err": ""}
vertex_color raw
{"ok": true, "cmd": "vertex_color", "data": {"applied": true, "semantic_encoding": "rgb*(0.6,0.6,0.15), blue=stored alpha", "vertex_color": "raw"}, "ms": 0.3, "err": ""}
voxel_backend boxes
{"ok": true, "cmd": "voxel_backend", "data": {"applied": false, "default": "boxes", "offered": ["boxes"], "voxel_backend": "boxes"}, "ms": 0.2, "err": ""}
debug none
{"ok": true, "cmd": "debug", "data": {"applied": false, "enabled": false, "state": {"bvh_box": false, ...}}, "ms": 0.0, "err": ""}
stats
{"ok": true, "cmd": "stats", "data": {"backends": {"camera": "atreeviewer.core.camera", "channels": "atreeviewer.render.channels", "materials": "core", "renderer": "wgpu", "resource": "core", ...}, ...}, "ms": 0.2, "err": ""}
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
assertion list, plus the total against the 45 second budget of contract 9.4.

Measured on CPython 3.13.11, an NVIDIA RTX 4060 Laptop GPU through Vulkan and
offscreen Qt, with the four shipped assets present:

| invocation | items | wall clock |
|------------|-------|------------|
| `python -m tests.selftest` | 319 pass, 11 skip (10 blocked), 0 fail, 0 error | 41.6 s of 45 s |
| `python -m tests.selftest --quick` | 304 pass, 14 skip, 0 fail, 0 error | 40.1 s of 45 s |
| `python -m tests.selftest --full --budget 75` | 320 pass, 10 skip, 0 fail, 0 error | 43.7 s |

Per suite, from that default run:

| suite | items | ms |
|-------|-------|----|
| `test_cli_end_to_end` (dev4) | 65 pass, 11 skip | 9891 |
| `test_format_synthetic` (dev4) | 31 pass | 129 |
| `test_static_checks` (dev4) | 9 pass | 1358 |
| `test_core_format` (dev1) | 84 pass | 6758 |
| `test_render_channels` (dev2) | 35 pass | 1404 |
| `test_ui_docks` (dev3) | 90 pass | 20200 |
| steps, the four assets and the JSON demo | 5 pass | 1900 |

Two thirds of the wall clock belongs to the sibling suites. The CLI suite stays
under ten seconds because the session tests share one warm CLI child: a fresh
child costs 0.25 s and its first frame 1.4 s. Exit codes: `0` clean, `1` a test
failed, `2` the harness could not run, `3` the time budget was exceeded.
`--full` additionally decodes assets A, B and C; `--quick` never reads the shipped
assets. Suites are plain `unittest`, pytest is not used anywhere
(`tests/test_static_checks.py` fails the build if it comes back).

A missing GPU driver or adapter is a failure, never a skip: `harness.require_gpu`
raises and the pixel suites report that the machine cannot produce the evidence.
An assertion that needs a contract member another owner has not landed keeps its
full body and raises `unittest.SkipTest` through `harness.skip_blocked`, which
names the owner, the contract section and the observed state in the blocked table.

Individual suites:

```
python -m unittest tests.test_cli_end_to_end -v
python -m tests.selftest --suite format --quiet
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

* no absolute machine path is written into any delivered file;
* the repository root holds only the five files allowed by contract section 1.

## Known limitations

These are the points where the CLI is correct but a sibling module has not
delivered the contract member yet. Each one has a live probe, an owner and a
failing-if-faked assertion in `tests/test_cli_end_to_end.py`, so the CLI starts
honouring the request the moment the module lands and nothing has to be rewired.

* `voxel_backend compute` is refused: `atreeviewer.render.channels` offers only
  `boxes` and `ViewerRenderer` has no `set_voxel_backend` (owner dev2, section 9.2).
  The boxes path draws real pixels and is the silhouette reference, but the
  boxes/compute agreement test cannot run.
* Five of the six overlay layer names exist (`voxel_grid_hint` is missing) and
  `ViewerRenderer.set_debug_layers` is absent, so `debug` maintains CLI state and
  answers `applied: false`; no overlay pixel evidence is possible yet (dev2, 9.2).
* `ViewerRenderer.attach_target` and `detach_target` are missing, so the GUI
  viewport keeps its own device context instead of sharing the headless one
  (dev2, 9.2, dev3 for the widget side).
* `material <i> double_sided on|off` refuses: `MaterialTable` has no
  `set_double_sided` and `MaterialParams` carries no resolved flag (dev1, 9.5).
* `AtreeResource.node_summary`, `cluster_summary` and `default_representation`
  are absent, so `describe` composes them from the arrays it can read and
  `RepresentationId.lod_error` is parsed out of the label (dev1, 9.5).
* Payload and array table refusals do not name their unit, so the contract 9.5
  wording `bytes` is unverified (dev1, 9.5).
* `atreeviewer/app.py` has not landed, so `python -m atreeviewer` prints the
  missing shell notice and exits 3 (dev3, 9.6). The offscreen smoke test drives
  `atreeviewer.ui.main_window.MainWindow` with the headless controller instead,
  which is the path the contract freezes in section 9.2.
* `test_ui_docks` and `test_core_format` together are 27 s of the 45 s budget, so
  the self test has about 3 s of headroom left. Trimming the Qt suite is the
  cheapest way to buy it back (owner dev3).
