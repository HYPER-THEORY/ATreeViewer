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

| layer | state |
|-------|-------|
| container format reader, CLI, test harness, synthetic asset generator | complete and self tested |
| `atreeviewer.core` resource model | not merged yet, the CLI reads files itself |
| `atreeviewer.render` wgpu renderer | not merged yet, the CLI renders through a CPU stub |
| `atreeviewer.ui` Qt widgets | not merged yet, `python -m atreeviewer` reports that |

Nothing in the CLI imports a sibling module eagerly. When dev1, dev2 or dev3 land,
the same commands start using the real resource, the real channels and the real
GPU without any change to `atreeviewer/cli`.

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
python -m atreeviewer                      # GUI, until dev3 lands it prints a notice
python -m atreeviewer --cli --json-stdio   # the CLI facade, one JSON reply per line
python -m atreeviewer.cli --load assets/yoshino_cherry_01/Tree_Yoshino_Cherry_01_D.atree \
    --json-stdio
python -m atreeviewer.cli --command "load path/to/tree.atree" --command info
python tests/selftest.py                   # the whole self test, about 6 seconds
```

Paths may be quoted (`load "C:/some path/tree.atree"`) and several commands may
share one line separated by `;`. Backslashes are never treated as escapes, so
Windows paths need no doubling. Exit status: `0` every command succeeded, `1` at
least one reply was `ok:false`, `2` the session could not start (unreadable input,
bad argument).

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
| `ping` | | liveness, returns the process time |
| `load` | `<path>` | parse an `.atree`, reset the session |
| `info` | | header, array table, materials, bounds |
| `nodes` | `[limit]` | node rows: children, instance, representation count |
| `representations` | `<node>` | representations coarse voxel to mesh |
| `select` | `<node...>` | replace the selection, no argument clears it |
| `unselect` | `<node...>` | remove nodes from the selection |
| `pick` | `[node] [index-or-label]` | choose the drawn representation, default finest |
| `channel` | `[name]` | read or set the visualisation channel |
| `camera` | `fit`, `orbit <dx> <dy>`, `pan <dx> <dy>`, `zoom <delta>` | drive the orbit camera |
| `render` | `<width> <height> [png_path]` | draw one offscreen frame |
| `material` | `list`, `<i> map <bc\|normal> <path>`, `<i> alpha_clip <value>` | material editing |
| `tab` | `new <kind> [title]`, `list`, `hide <i>`, `show <i>` | tab model |
| `layout` | `<tabs\|split_h\|split_v\|grid>` | dock layout mode |
| `stats` | | counters, per command timings, active backends |
| `help` | `[command]` | grammar summary |
| `quit` | | leave the REPL |

Channels are `shade`, `vertex_normal`, `vertex_tangent`, `vertex_color`, `uv0`
to `uv3`, `base_color`, `detailed_normal`. `channel` without an argument reports
which of them the loaded asset can actually feed, so a missing tangent stream
never renders as a silent black.

A complete session:

```
$ python -m atreeviewer.cli --json-stdio --stub-renderer
load cache/selftest/synth/default_lz4.atree
{"ok": true, "cmd": "load", "data": {"nodes": 5, "clusters": 9, ...}, "ms": 3.1, "err": ""}
select 0
representations 0
pick
channel vertex_normal
render 64 64 shot.png
stats
quit
```

## Self test

```
python tests/selftest.py [--suite NAME] [--budget 60] [--full] [--quick]
                        [--refresh] [--no-demo] [--quiet] [--list] [--json PATH]
```

One command runs everything: synthetic asset generation, the container format
suite, the cross process CLI suite, the static repository checks and the end to
end JSON demo. Output is a per item timing table, a per suite summary, the state
of every sibling subsystem and the total against the 60 second budget.

```
TOTAL 86 pass, 0 fail, 0 error, 1 skip in 6.00s of the 60s budget
```

Measured on CPython 3.13.11 with the four shipped assets present:

| invocation | items | wall clock |
|------------|-------|------------|
| `python tests/selftest.py` | 86 pass, 1 skip | 6.0 s |
| `python tests/selftest.py --full` | 87 pass, 0 skip | 6.5 s |
| `python tests/selftest.py --quick` | 80 pass, 1 skip | 5.4 s |

About five seconds of that is thirty five subprocess spawns, each paying the
interpreter start and the numpy import; the in process format and behaviour tests
together take 0.1 s. Exit codes: `0` clean, `1` a test failed, `2` the harness
could not run, `3` the time budget was exceeded. `--full` additionally decodes
assets A, B and C; `--quick` never reads the shipped assets. Test suites are plain
`unittest`, pytest is not used anywhere (`tests/test_static_checks.py` fails the
build if it comes back).

Individual suites:

```
python -m unittest tests.test_cli_end_to_end -v
python tests/selftest.py --suite format --quiet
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
* Qt is imported only under `atreeviewer/ui/` and `atreeviewer/app.py`;
* no absolute machine path is written into any delivered file;
* the repository root holds only the five files allowed by contract section 1.

## Known limitations

* `render` produces correct geometry only through the CPU stub: it is a real
  projection of the selected clusters, not a shaded rasterisation. It exists so
  the CLI, the tests and the GUI wiring can be finished before dev2 lands.
* `material <i> map ...` stores and reports the map path; applying it to a
  texture needs the dev2 renderer.
* `layout` and `tab` maintain the model the dev3 docks will read, they cannot
  move a widget that does not exist yet.
* The CLI reads containers with its own numpy decoder. Once `atreeviewer.core`
  is merged it delegates, and `stats.backends.resource` flips from `fallback` to
  `core`; every test already asserts on that field instead of on the module.
