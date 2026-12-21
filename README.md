# ATreeViewer

Viewer and tooling for baked Assembly Tree `.atree` assets: a 146 instance cherry
tree stored as a binary hierarchy whose nodes carry **representations** -- voxel LOD
levels and triangle meshes -- decoded with numpy
and drawn through wgpu.

## Record status

Four families of references in this file and under `docs/` name retired paths. They are
history, not live pointers, and they are left in place because they record what was
measured rather than what is currently runnable:

- The forensic record set was removed: the whole `docs/review/` tree (audit reports,
  one-shot probe scripts, bracket logs), plus `docs/order_impact.md` and
  `docs/v4_gaplist.md`. The four standing documents are `ARCHITECTURE.md`,
  `CONTRACT.md`, `FORMAT.md` and `NAMING.md`. The retired text is readable in git at
  commit `c8ed955`.
- The one-off forensic probes of the format 4 investigation were retired from
  `tools/` with the format 5 migration: `tools/_v4survey.py` and `tools/v4_layout.py`
  (the v3/v4 layout surveys), `tools/_nvab.py` and `tools/_nvdata.py` (the
  normal-channel scratch comparisons). None had a live consumer. The checks that
  survived are the gates (`tools/_scan.py`, `tools/_order_scan.py`,
  `tools/_mip_scan.py`, `tools/_ladder_scan.py`, `tools/_run_audit.py`, all reading
  the format 5 layout) and the maintained utilities (`tools/check_ascii.py`,
  `tools/check_py310.py`, `tools/visual_acceptance.py`, `tools/pixel_baseline/`,
  `tools/outward_freeze.json`); the historical naming ledgers `tools/_rename.py` and
  `tools/_apply_naming.py` stay as the record of the rename. The deleted probes are
  readable in git at commit `cb81dee`; the naming and contract rows that quoted them
  as runnable have since been reaped, so the four names stand in `docs/NAMING.md` and
  `docs/CONTRACT.md` only as retired tools.
- `tests/test_ui_app.py` was retired by the user's decision, because it started a fleet
  of independent GUI child processes. Sentences that name it, its 104 cases or its
  timings describe the tree before that change. Its requirement evidence was moved:
  requirement row 4.3 now points at `test_ui_docks.TestEmptyViewportResize`, row 1's gap
  note now points at `test_ui_docks`, and the launched-window posture readback that the
  retired suite carried has no live case (recorded in
  `tests/test_cli_end_to_end.py`'s `REQUIREMENT_GAPS` commentary).
- The `[cache/tmp/pNN_*.txt]` tags the timing narrative carries are scratch run logs, not
  an archive. Only the four `p10_test_*.txt` files are still on disk; the `p14`, `p15` and
  `p16` logs this page quotes were written into a working directory that has since been
  cleaned, so every bracketed tag below names the run a figure came from rather than a file
  a reader can open. Where this wave could re-take a reading it did, and the sentence says
  which tree the numbers belong to.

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
In the tree this page measures (main `9f178e9`: the contract 10.8 re-cut, the 10.21 ratification
and the 10.22 to 10.25 rulings, the dev4 phase 8 and phase 10 commits, the dev3 phase 9 to 12
work, dev1's core strictness commit `331dbf7`, which stamped later than its own merge and
never reached main until it was integrated after the fact as `94e3e9c` and audited in contract
10.29, and the dev4 phase 13 and phase 14 record re-bases, with the phase 14 load witness
`4a5ee27`/`80e5429`/`cb53207` that contract 10.30 dispatched merged under the 10.31 ruling; on top
of that main the dev4 phase 15 branch commit `40514a5`, the witness pair and the cli trims that
10.31 dispatched) all eight debt
rows read RESOLVED and the blocked
table is empty, so that mechanism currently has nothing to say.

Requirement 1 through 8 have a row each in the coverage map under `Commands` below,
and `tests/test_static_rules.py` fails the run when a row loses its verb, its test,
its acceptance frame or its stated reason. The delivered run is the default
invocation of `tests/selftest.py`; `--quick` and `--full` are the same suite with
cases removed or added, the summary prints which cases the run being reported
did not measure, and every recorded number prints with the load witness pair of contract 10.30 and
10.31 beside it.

### Format and vocabulary scope

Read this before the command tables and the captured replies below, because the rulings
it lists are frozen and every one of the five points is landed code; the rest was the wave-1 gap list, retired by the docs prune in `56b44a5`.

* **One format version.** `SUPPORTED_FORMAT_VERSIONS = (5,)` in the reader
  (`atreeviewer/core/container.py:38`), with the bundled fallback reader keeping its own
  copy in `atreeviewer/cli/_fallback.py`, so a file carrying any other version is
  **refused, not downgraded**, and the refusal names both numbers -- the one the file
  actually carries and the one this build reads, `... this build reads format 5`
  (`ContainerHeader.validate`, `FallbackResource._parse_header`).
  There is no downgrade path, no compatibility branch and no plan to read an old asset.
  The header length is not a discriminator for this either: eleven counts and a fixed
  element-size table can describe a payload this build does not read, so the version
  field alone is what refuses a stale file (`docs/FORMAT.md` is the byte level authority).
* **The shipped assets are four files.** The scan is one directory deep:
  `find_assets` globs `ASSET_GLOB = "*.atree"` (`resource.py:ASSET_GLOB`, `find_assets`)
  inside `assets/yoshino_cherry_01`, so it returns the four top-level assets and cannot
  see a subdirectory, and `tests/test_core_format.py:test_find_assets` pins that count at
  four. Every suite, harness call and pixel baseline walks exactly that set of four.
* **LOD 0 is the finest level.** A node's representation list comes back in container
  storage order, fine to coarse, with the node's mesh appended after every voxel level,
  so the list is not monotonic in `lod_error` and its last element is not its finest
  (`docs/CONTRACT.md` 10.79). Both ends are named by value through `finest_voxel` and
  `coarsest_voxel`, ties broken by the smallest LOD index, and a positional read of the
  list is banned (10.80, 10.81). That is landed code in both readers, and each half names
  the order it walks: `core/model.py:HierarchyIndex.representations` (def `:684`) returns the
  stored order and forbids a sort, and `cli/_fallback.py:representations` walks it.
* **`part` and `cluster` are retired as viewer nouns.** The viewer-facing word for a
  drawable thing is `representation`; the file's rows keep the builder's names, and
  `docs/FORMAT.md` is the mapping between the two (`docs/NAMING.md` owns the
  spellings, `docs/CONTRACT.md` 10.87 owns the bundling). The rename moves no bytes: the
  payload is located by the header's eleven counts and a fixed element-size table, never
  by a name.
* **Draw space values are `local` and `assembly`.** `render/geometry.py:91-93` is the lane
  table and `normalize_draw_space` (`:909-925`) refuses anything else rather than quietly
  treating it as the other space, in the same commit as the rename above (10.86).

Two consequences for the material below this list: the captured JSON replies and the
command descriptions quoted from `atreeviewer/cli/protocol.py` were recorded before the
10.79 order flip and the 10.86 space rename, so a reply that prints `"space": "assembly"`
next to a retired row key, or a `node %d voxel LOD %d` label whose number still counts from
the coarse end, is an honest record of the tree this page measured and not the target
vocabulary. dev4 re-records them in the flip commit; the requirement matrix rows are
pinned by `tests/test_static_rules.py` against the map data in
`tests/test_cli_end_to_end.py`, so those cells move in that commit too and are deliberately
untouched here.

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
python -m tests.selftest                   # the whole self test: 1190 pass, 0 fail, 0 error, 8 skip
                                           # in 32.51 s of the 50 s guard contract 10.8 set for it,
                                           # measured 2026-12-21 offscreen (the 36.12 s this line
                                           # carried was the run before the shipped-bake count
                                           # assertions were retired, and contract 10.92 still
                                           # records the run that stopped past the guard on e11385d:
                                           # 52.38-55.68 s, exit 3, 2026-12-14)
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

The line is strict JSON, so it holds no `NaN` and no `Infinity`, and a number a
command asks for has to be finite: `nan`, `inf`, `-inf` and `infinity` are refused
at the argument rather than added to the session (contract 10.76). A non-finite
value that reaches the envelope from somewhere else turns that reply into a
failure naming the field that held it.

### Commands

| command | arguments | result |
|---------|-----------|--------|
| `ping` |  | liveness check, returns the process time |
| `load` | `<path>` | parse an .atree file and reset the session |
| `load_async` | `<path>` | start a background parse, readiness is reported by info and wait |
| `wait` | `[timeout_s]` | block until a pending async load finishes |
| `info` |  | container header and array table of the loaded asset |
| `describe` | `[node] [representation]` | asset detail, node summary and representation summary |
| `nodes` | `[limit]` | node list with children, instance and representation count |
| `node` | `drawn \| draw <node...> [subtree] \| undraw <node...> [subtree] \| toggle <node...> [subtree] \| draw all \| draw none` | the draw set: the viewport holds exactly this list, it starts empty, and nothing cascades |
| `representations` | `<node>` | representations of one node in the container's stored order -- finest voxel first, mesh last (10.79, `HeadlessController.representations`); `index` is a row's place in that list and what `pick <number>` resolves first |
| `select` | `<node...>` | replace the selection, no argument clears it |
| `unselect` | `<node...>` | remove nodes from the selection |
| `pick` | `[index-or-label] \| <node> <index-or-label>` | choose the representation drawn: a lone argument is the representation of the selected node, a leading node picks on that node, no argument restores that node's default |
| `channel` | `[name]` | read or set the visualization channel |
| `vertex_color` | `<raw\|semantic>` | how the vertex color channel is interpreted |
| `voxel_backend` | `<hardware\|compute>` | how voxel representations are drawn |
| `voxel_granularity` | `<voxel\|voxel_brick>` | what a drawn voxel box stands for: one cell or one stored brick |
| `debug` | `<layer\|all\|none> [on\|off]` | toggle a debug overlay layer |
| `camera` | `fit\|orbit <dx> <dy>\|pan <dx> <dy>\|zoom <delta>` | drive the orbit camera |
| `render` | `<width> <height> [png_path]` | draw one frame offscreen and measure the pixels; answers with nothing loaded, and the frame is the background gradient |
| `material` | `list \| show <i> \| models \| <i> load <t3d-path> \| <i> model <name> \| <i> param <name> <value...> \| <i> reset \| <i> map <bc\|normal> <path> \| <i> clear_map <bc\|normal> \| <i> alpha_clip <value> \| <i> double_sided <on\|off>` | material editing; `load` applies a `.T3D` material instance to the row |
| `tab` | `new <hierarchy\|viewport\|material> [title] \| list \| hide <index> \| show <index>` | tab model |
| `layout` | `<tabs\|split_h\|split_v\|grid>` | dock layout mode |
| `stats` |  | session counters, timings and active backends |
| `help` | `[command]` | grammar summary |
| `quit` |  | leave the REPL |

Channels come in the two groups the viewport dropdown prints. The vertex group is
`vertex_normal`, `vertex_tangent`, `vertex_color`, `uv0` to `uv3` and `material_id`;
the material group is `base_color`, `world_normal`, `roughness`, `metallic`,
`specular` and `subsurface_color`. `channel` without an argument reports which of
them the loaded asset can actually feed, so a missing tangent stream never renders
as a silent black. Only the vertex group depends on what the file carries: a bake
with two UV sets does not offer `uv2`, and one with no colour stream does not offer
`vertex_color`. The six material channels do not follow the maps, they follow the
shading model, so they stay switchable on an asset whose materials name no texture
at all: such a frame paints the authored parameters instead of the map, which is
the same degrade-don't-hide rule contract section 5 has always applied to a map
whose file went missing. Requesting a vertex output the asset lacks is refused with
the reason and the list you may use instead:

```
channel 'uv2' is not available: the asset has 2 UV set(s) (available: vertex_normal vertex_tangent uv0 uv1 material_id base_color world_normal roughness metallic specular subsurface_color)
```

and the same sentence, without the available list, is the `reason` on that channel's
row of the `catalog` in every `channel` reply, while `available` stays the list you
may actually switch to. Whether a map is really behind a material channel is a
different question, and `material <i> show` answers it: `base_color_map` and
`normal_map` name the files, and an empty string there means the channel is painting
the authored value.

Every material row carries a shading model, and the model decides which parameters
exist. `standard` is the metallic/roughness pair the viewer shipped with;
`megaplant_leaves` and `megaplant_trunk` are the two Assembly Tree ports, and
`material models` prints each one's parameter list with its authored range. A
parameter belongs to exactly one model, so `material 0 param roughness 0.4` on a row
switched to the leaf material is refused with
`material parameter 'roughness' belongs to standard, not to megaplant_leaves` instead
of switching the model back and losing everything the leaves had. `material <i> load
<t3d-path>` reads a material instance as authored (a `.T3D` file) and pushes what the
port understands into that one row: it answers with the model it resolved, the values
it applied, the map files it found next to the material, the parameters it has no
equation for (`ignored`), and the parameters the file named that belong to another
shading family (`not_applied` inside `applied`). The last two are not written into the
row: a slider the model has no equation for would ride into every preset and make the
row unsavable, so it is reported as dropped instead of applied.

```
material 0 load C:/.../MI_Yoshino_Cherry_01_Foliage.T3D
{"ok": true, "cmd": "material", "data": {"index": 0, "name": "MAT_BARK_A", "source": "C:/.../MI_Yoshino_Cherry_01_Foliage.T3D", "material": "MI_Yoshino_Cherry_01_Foliage", "model": "megaplant_leaves", "applied": {"normal_strength": 1.5, "specular_max": 0.55, "translucency_controls": [1.0, 2.0, 1.02], ..., "not_applied": ["roughness_ao"]}, "maps": {"base_color": "C:/.../T_Yoshino_Cherry_01_Foliage_CA.TGA", "normal": "C:/.../T_Yoshino_Cherry_01_Foliage_NT.TGA"}, "ignored": ["Noise Tint Tiling", "Roughness Health Mask", "Health Offset", ...], ...}, "ms": 2.62, "err": ""}
```

The row keeps the loaded file's name and path as `source_material`, so `material
list` shows which rows came from an authored instance, and a leaf material arrives
`double_sided: true` because that is what the port's own back face rule says. Nothing
about a load is written back to the `.atree` or the `.T3D`: it is a session level
edit, and reloading the asset forgets it.

A material table that cannot be built is an error, not a degradation. `load` answers
`ok: false` with `building the material table failed (<Exception>: <detail>), so
materials cannot be used; the resource names ...`, and the resource is not adopted at
all, so no half configured session is left behind. The same holds when the renderer
refuses the table for a frame: the reply says `the renderer refused the material table
(...)`, and neither a frame nor a png is reported. Only a file that went missing after
it was assigned stays silent, because that table itself is fine.
`vertex_color` picks `raw` or `semantic`
(`rgb*(0.6, 0.6, 0.15)` with blue carrying the stored alpha), `voxel_backend`
picks `hardware` or `compute`, `voxel_granularity` picks what one drawn box stands
for (`voxel` for one occupied cell, `voxel_brick` for the range one `PackedBrick`
stores) and `debug` toggles the six overlay layers named in
contract section 9.2. Every one of them answers `applied: false` when the active
renderer cannot honour the request instead of pretending it did, and each reply
carries the evidence for that answer: `pending` says the request is stored until
the next frame, `renderer` names the class the session is bound to and `wired`
says whether `set_debug_source` and `set_debug_selection` were fed (contract 10.3,
an overlay with no source draws nothing). `material list` adds `table_class`, so a
refusal always says which object was probed.

`default_representation` answers with exactly the seven keys contract 10.1 freezes,
`node, representation_index, kind, label, lod_error, is_voxel, space`, and `pick` reports those
plus `changed` and `selected`. They are plain dicts on every path: dev1's
`RepresentationId` never crosses the controller boundary, because both the JSON
protocol and the UI consume dicts. `describe` forwards `node_summary` and
`representation_summary` from `AtreeResource`, so the reporting fields follow dev1's key
set instead of a remembered list.

`render` measures the frame it drew: the reply carries the RGBA block statistics
(coverage, per row endpoints of the `#bdc3c7` to `#2c3e50` sky/ground ramp read at the session's
own camera, foreground histogram) so a black or empty draw fails rather than passing. The
first frame in a process also pays the adapter and shader set-up. Re-probed on the final tree with
`--json-stdio` children, that first `render` command measures 1.95 s at 96x64 and 2.14 to 3.08 s at
1280x800 with a cold driver cache, and the same command measured 1.13 to 1.15 s in the earlier
probes of this round taken back to back, when the driver had already built the pipeline: the size
barely matters, the device state does. This tree's children (offscreen, four fresh children,
2026-12-20) answer the first frame at 3.25 to 3.46 s at 1280x800 and 3.35 s at 96x64, of which
`submit_ms` is 81.1 ms, so the set-up is the wait rather than the draw. Each frame after it costs
0.136 to 0.139 s at 1280x800 on this build, where that probe read 0.06 to 0.08 s (the draw itself
0.25 to 0.29 ms then, `submit_ms` 0.341 ms now) and about 0.002 s at 96x64, which holds here too.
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
`pixels` block whose rows sit on the contract 10.38 ramp for the session's startup camera, top row
[115, 128, 139] and bottom row [63, 80, 96], which is what
`test_cli_empty_session.EmptySessionWireTest` reads back off the wire. The facade method the
viewport tab calls, `render_to_target`, answers the same frame and is not a REPL verb, so the
REPL still answers `unknown command 'render_to_target'` exactly as it did before; the pair is
`FRAME_VERBS` in the controller, and `EmptySessionFrameTest` proves both doors return the same
signature. The fourteen data verbs (`channel`, `debug`, `describe`, `info`, `material`, `node`,
`nodes`, `pick`, `representations`, `select`, `unselect`, `vertex_color`, `voxel_backend`,
`voxel_granularity`, which
is exactly `HeadlessController.REQUIRES_ASSET`) keep the refusal word for word, `no asset loaded,
run 'load <path>' first`, and a frame asked while the *first* decode is still running refuses with
`a load is still running, run 'wait' first`. No wgpu device exists until a frame is asked for: an
empty REPL session answers its first reply in 0.20 s here (the phase 10 probe below reads 0.17 s)
and stays at zero devices however many verbs it answers, which
`EmptySessionPostureTest` checks against the device cache, and on a machine that cannot enumerate
an adapter both frame doors answer one line naming the cause (`no wgpu device (a missing driver or
adapter is a failure, not a skip): RuntimeError: ...`) with no traceback, no png and no renderer,
which the same class proves by replacing `atreeviewer.render.device.get_device` with a refuser.

The empty session, from this checkout over the same transport, with nothing loaded. Verbatim except
that the `debug_layers` map, the `view` and `proj` matrices the frame now publishes, the
submit/readback/stats split, the `renderer_notes` disclosure the frame answers with, the
`foreground_levels` and `foreground_histogram_cap` pair that says how much of the frame the eight
bucket histogram left out, a few trailing keys and the png directory are elided the way the block
below elides them:

```
$ python -m atreeviewer.cli --json-stdio
stats
{"ok": true, "cmd": "stats", "data": {"backends": {"resource": "none", "camera": "none", "renderer": "wgpu", "channels": "atreeviewer.render.channels", "materials": "core", "python": "3.13.11"}, "loaded": "", "tabs": 0, "selected": [], "loads": 0, "renders": 0, "errors": 0, "metrics": {"frames": null, "last_frame_ms": null, "adapter": null, "geometry_uploads": null, ...}, "session_s": 0.005, ...}, "ms": 5.2168, "err": ""}
render 1280 800 empty.png
{"ok": true, "cmd": "render", "data": {"width": 1280, "height": 800, "renderer": "ViewerRenderer", "backend": "wgpu", "asset": null, "items": 0, "gpu_ms": 77.388, "ms": 1456.997, "channel": "vertex_normal", "vertices": 0, "indices": 0, "geometry_notes": [], "pixels": {"width": 1280, "height": 800, "coverage": 0.0, "covered_pixels": 0, "signature": "a69f61e1ea53226d", "foreground_signature": "da39a3ee5e6b4b0d", "foreground_histogram": {}, "top_row_rgb": [115, 128, 139], "bottom_row_rgb": [63, 80, 96], "background_top": [116, 128, 139], "background_bottom": [63, 80, 96], "max_background_deviation": 1, "background_rows": 800, "mean_rgb": [88, 102, 116], "format": "1280x800x4", "source": "renderer"}, "png": ".../empty.png"}, "ms": 1552.921, "err": ""}
describe 0
{"ok": false, "cmd": "describe", "data": {}, "ms": 0.0099, "err": "no asset loaded, run 'load <path>' first"}
nodes 2
{"ok": false, "cmd": "nodes", "data": {}, "ms": 0.0042, "err": "no asset loaded, run 'load <path>' first"}
quit
{"ok": true, "cmd": "quit", "data": {"bye": true}, "ms": 0.0064, "err": ""}
```

`stats` proves the posture from the other side: the session answers with `resource: none`, zero
loads and `frames: null`, and no device has been touched. The `render` line is the first frame the
process ever draws, so its 1552.92 ms envelope is the cold device and renderer while the draw itself
is the 77.39 ms of `gpu_ms` inside `data`. `a69f61e1ea53226d` is the frame signature the suite pins
row by row, `da39a3ee5e6b4b0d` is `sha1(b"")[:16]`, the hash of no foreground pixel at all, and
`max_background_deviation: 1` is the dither's own step (contract 10.40): the pixel twin and the
model agree to one byte, every one of the 800 rows is on the ramp, and the published row means,
endpoints and `mean_rgb` are unchanged because the noise is symmetric.
Those rows are no longer the endpoint literals: contract 10.38 makes a pixel's colour the elevation
of the world ray behind it, so the same session camera pointed level reads [168, 175, 181] over
[65, 82, 98], and (189, 195, 199) and (44, 62, 80) are the two mix constants the zenith and nadir
rays reach.

A complete session, with the real replies from this checkout (data truncated):

```
$ python -m atreeviewer.cli --json-stdio
load cache/selftest/synth/default_lz4.atree
{"ok": true, "cmd": "load", "data": {"backend": "core", "format_version": 5, "path": "cache/selftest/synth/default_lz4.atree", "nodes": 5, "representations": 9, "mesh_representations": 2, "voxel_representations": 7, "instances": 3, "leaf_nodes": 3, "materials": ["MAT_BARK_A", ...], "channels": ["vertex_normal", ...], "load_ms": 6.44}, "ms": 13.02, "err": ""}
select 0 1
{"ok": true, "cmd": "select", "data": {"added": [0, 1], "count": 2, "selected": [0, 1]}, "ms": 0.02, "err": ""}
node draw 0 1
{"ok": true, "cmd": "node", "data": {"action": "draw", "changed": [0, 1], "changed_count": 2, "drawn": [0, 1], "drawn_count": 2, "nodes": 5, "selected": [0, 1], "subtree": false}, "ms": 0.02, "err": ""}
describe 0
{"ok": true, "cmd": "describe", "data": {"target": "node", "node": 0, "representation": 7, "published_representation": 7, "requested": null, "node_summary": {"node": 0, "leaf": false, "voxel_levels": 1, "representations": 1, "voxel_representations": [7], "mesh_representation": null, "representation_labels": [...], "default_representation": {"node": 0, "representation_index": 7, "kind": "voxel", "label": "node 0 voxel LOD 0 (1.0000)", "lod_error": 1.0, "is_voxel": true}, "space": "assembly", ...}, "representation_summary": {"representation_index": 7, "kind": "voxel", "space": "assembly", "owner_node": 0, "voxels": 67, "bricks": 2, "elements": 2, "materials": [0, 1], ...}, "state": {"channel": "vertex_normal", "debug_layers": {"representation_bounds": false, ...}, ...}, ...}, "ms": 0.28, "err": ""}
pick
{"ok": true, "cmd": "pick", "data": {"changed": false, "representation_index": 8, "kind": "voxel", "label": "node 1 voxel LOD 0 (0.8000)", "lod_error": 0.8, "node": 1, "selected": [0, 1], "space": "assembly"}, "ms": 0.08, "err": ""}
channel
{"ok": true, "cmd": "channel", "data": {"all": ["vertex_normal", ...], "available": ["vertex_normal", ...], "catalog": [{"available": true, "code": 0, "group": "vertex", "label": "Normal", "name": "vertex_normal", "reason": "", "voxel_representation": null}, ...], "channel": "vertex_normal", "debug_layers": ["bvh_box", "lod_sphere", "representation_bounds", "mip_label", "selection_hull", "voxel_grid_hint"], "exclusive": true, "vertex_color_modes": ["raw", "semantic"], "voxel_backends": ["hardware", "compute"], "voxel_granularities": ["voxel", "voxel_brick"]}, "ms": 5.81, "err": ""}
render 48 48 frame.png
{"ok": true, "cmd": "render", "data": {"backend": "wgpu", "channel": "vertex_normal", "items": 2, "gpu_ms": 88.68, "ms": 1375.8, "pixels": {"coverage": 0.10981, "signature": "e5f9138c31c19fdb", ...}, "renderer": "ViewerRenderer", "voxel_backend": "hardware", ...}, "ms": 1400.29, "err": ""}
vertex_color semantic
{"ok": true, "cmd": "vertex_color", "data": {"applied": true, "pending": false, "renderer": "ViewerRenderer", "semantic_encoding": "rgb*(0.6,0.6,0.15), blue=stored alpha", "vertex_color": "semantic"}, "ms": 0.24, "err": ""}
voxel_backend compute
{"ok": true, "cmd": "voxel_backend", "data": {"applied": true, "default": "hardware", "offered": ["hardware", "compute"], "pending": false, "renderer": "ViewerRenderer", "voxel_backend": "compute"}, "ms": 21.31, "err": ""}
debug all on
{"ok": true, "cmd": "debug", "data": {"applied": true, "enabled": true, "layers": {"bvh_box": {"applied": true, ...}, ...}, "pending": false, "renderer": "ViewerRenderer", "state": {"bvh_box": true, ...}, "target": "all", "wired": {"selection": true, "source": true}}, "ms": 0.09, "err": ""}
stats
{"ok": true, "cmd": "stats", "data": {"backends": {"camera": "atreeviewer.core.camera", "channels": "atreeviewer.render.channels", "materials": "core", "renderer": "wgpu", "resource": "core", ...}, "metrics": {"frames": 1, "last_frame_ms": 88.679, "voxel_backend": "compute", ...}, ...}, "ms": 0.25, "err": ""}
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

The delivered run is the default tier: `python tests/selftest.py` against the 50 s guard is the number
this repository is held to, and on `4082ce3` it is neither green nor finished -- the delivered command
stopped at 61.45 s with exit 3, finished runs of it cost 54.19, 60.85 and 61.55 s with 1 fail, and one finished run with a real Qt window cost 78.13 s with 17 fails, so contract 10.94 is the reading rule and this sentence the surviving record, because the dated run log that held those measurements was retired by the docs prune in `56b44a5`. `--quick` drops the shipped
assets, `--full` adds the extra tier back, and the summary prints which cases the default excludes and their cost.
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
the brief: 11 of the 18 rows are tied to a ruling, 7 are dev4's narrowest reading of the
number against the API that answers it.

| req | what dev4 reads it to mean | CLI verbs | test that runs it | tier | visual_acceptance frame | status |
|-----|------------------------------|-----------|--------------------|-----------------------|--------------------------|--------|
| 1 | the tool is an application window with docks that opens with no asset loaded | `tab` `layout` `stats` `render` | `test_cli_empty_session.EmptySessionWireTest.test_the_wire_answers_state_verbs_and_keeps_the_envelope`, `test_cli_empty_session.EmptySessionWireTest.test_the_wire_refuses_data_verbs_and_answers_frame_verbs`, `test_cli_empty_session.EmptySessionFrameTest.test_the_png_is_the_gradient_row_by_row`, `GuiLinkageTest.test_offscreen_window_starts_loads_and_closes` | delivered | `01_empty_window` `01_empty_viewport` | proven |
| 2 | the .atree container is read from disk: header, array table, lz4 framing, and a rejected file states why | `load` `info` `nodes` | `test_cli_empty_session.EmptySessionWireTest.test_the_wire_answers_state_verbs_and_keeps_the_envelope`, `MalformedContainerTest.test_bad_magic`, `FallbackParityTest.test_the_fallback_never_replaces_the_default_reader` | delivered | `02_loaded_window` `02_viewport_after_load` | proven |
| 3.1 | geometry is a node tree whose leaves carry representations, mesh representations and voxel representations, in the stored order | `nodes` `representations` `describe` | `RealAssetTest.test_representations_follow_the_stored_order`, `RealAssetTest.test_drawn_real_nodes_render`, `SyntheticSessionTest.test_full_chain` | delivered | `02_hierarchy_outliner` | proven |
| 3.2 | exactly one representation per node is chosen for drawing, and the choice can be changed and cleared | `pick` `select` `unselect` | `SyntheticSessionTest.test_selection_and_representation_rules`, `SyntheticSessionTest.test_pick_defaults_to_the_selected_node`, `RepresentationChoiceSurvivesSelectionTest.test_a_pick_survives_clicking_another_row`, `RepresentationChoiceSurvivesSelectionTest.test_dropping_a_row_from_the_selection_keeps_its_choice` | delivered | `04_representation_list` `04_representation_switched` | proven |
| 4.1 | the hierarchy is browsable outside the GUI: counts, bounds, instances and per node detail | `nodes` `describe` `info` | `SyntheticSessionTest.test_full_chain`, `PristineSessionTest.test_describe_reports_null_for_an_unmeasured_metric` | delivered | `02_hierarchy_outliner` `02b_outline_row_text` | proven |
| 4.2 | drawing is an explicit set the session answers for, and a frame that overflows device memory is stated and survived, not crashed | `select` `node` `render` `stats` | `RealAssetTest.test_drawn_real_nodes_render`, `NodeDrawSetTest.test_nothing_is_drawn_until_the_frame_is_asked_for`, `test_cli_vram_pressure.FullSelectionPressureTest.test_selecting_every_node_states_its_limit_and_the_session_recovers`, `test_cli_vram_pressure.FullSelectionEvictionTest.test_every_node_of_the_asset_evicts_and_the_scene_still_clears_to_the_gradient`, `test_cli_vram_pressure.EvictionChurnSurvivalTest.test_rotating_selections_under_a_256_kib_ceiling_keep_the_child_alive` | delivered + full (3 cited cases run in --full only) | `03_selection_empty_frame` `03_selection_single_viewport` `03_outline_drawn` | proven |
| 4.3 | the viewport background is the dithered elevation ramp from #bdc3c7 to #2c3e50 mixed per pixel ray and geometry is what leaves it | `render` | `PixelEvidenceTest.test_background_gradient_and_geometry`, `test_cli_empty_session.EmptySessionFrameTest.test_the_png_is_the_gradient_row_by_row`, `test_cli_empty_session.EmptySessionWireTest.test_the_wire_png_is_the_gradient`, `test_render_channels.RenderChannelTest.test_background_gradient_endpoints`, `test_render_channels.EmptyViewportFrameTest.test_the_empty_ramp_is_dithered_and_repeats`, `test_ui_docks.TestEmptyViewportResize.test_an_idle_empty_viewport_repaints_the_gradient_once_after_a_resize` | delivered | `01_empty_viewport` `01_empty_viewport_gradient_*` | proven |
| 4.4 | frame cost is visible to the user and rendering stops when the view is static; no minimum frame rate is set | `stats` `render` `camera` | `SyntheticSessionTest.test_documented_acceptance_chain`, `ControllerBehaviourTest.test_frame_surface_reports_measured_numbers`, `ControllerBehaviourTest.test_camera_state_is_composed_from_public_attributes` | delivered | `05_default_channel_hud` `08_idle_stopped` | proven |
| 4.5 | the full debug overlay set exists and every layer changes the drawn frame | `debug` `render` `select` | `NewVerbTest.test_debug_layer_grammar`, `PixelEvidenceTest.test_debug_layers_change_pixels` | delivered | no frame (reason below) | no frame |
| 5.1 | material map sampling reaches the drawn channels, so a bound base colour or normal map changes pixels | `material` `channel` `render` | `NewVerbTest.test_material_maps_round_trip`, `PixelEvidenceTest.test_material_maps_sample_into_the_colour_channels` | delivered | `09_material_editor` `09_materials_window` | proven |
| 5.2 | the visualization channel is switchable, availability follows the asset, and both voxel backends show the same set | `channel` `voxel_backend` `voxel_granularity` `render` | `SyntheticSessionTest.test_channel_availability_follows_the_asset`, `PixelEvidenceTest.test_channels_are_mutually_exclusive`, `PixelEvidenceTest.test_hardware_and_compute_silhouettes_agree`, `NewVerbTest.test_voxel_granularity_switch` | delivered | `06_channel_*` | proven |
| 5.3 | the vertex colour channel can be read raw or as a semantic id | `vertex_color` `channel` `render` | `NewVerbTest.test_vertex_color_modes`, `PixelEvidenceTest.test_vertex_color_modes_are_visible_on_screen` | delivered | `06_channel_vertex_color` | proven |
| 5.4 | alpha clip and double sided are user state, 0.333 by default, and 0.0 is a value rather than a sentinel | `material` `render` `select` | `NewVerbTest.test_material_double_sided_switch`, `PixelEvidenceTest.test_alpha_clip_discards_fragments` | delivered | `09_material_editor` | proven |
| 6 | one JSON object per line over stdin and stdout, a documented grammar, and an error reply instead of a traceback | `ping` `help` `quit` `load` `render` | `EnvelopeTest.test_ping_and_preload`, `test_cli_empty_session.EmptySessionWireTest.test_the_wire_answers_state_verbs_and_keeps_the_envelope`, `NewVerbTest.test_grammar_lists_the_new_verbs`, `GrammarErrorTest.test_each_error_path`, `GrammarErrorTest.test_every_line_this_conversation_wrote_is_strict_json`, `NumberProtocolTest.test_the_envelope_writes_no_number_json_has_no_name_for`, `test_cli_empty_session.EmptySessionWireTest.test_the_wire_refuses_a_non_finite_camera_argument_and_still_steers`, `test_cli_empty_session.EmptySessionPostureTest.test_a_machine_without_an_adapter_refuses_the_frame_in_one_line`, `ControllerBehaviourTest.test_command_surface_is_complete` | delivered | no frame (reason below) | no frame |
| 7.1 | dependencies, bindings and the asset directory are resolved at run time and reported, never hardcoded | `info` `stats` | `PackageEntryTest.test_info_flag_reports_the_real_backends`, `test_cli_empty_session.EmptySessionWireTest.test_the_wire_answers_state_verbs_and_keeps_the_envelope`, `PristineSessionTest.test_stats_reports_the_active_backends` | delivered | no frame (reason below) | no frame |
| 7.2 | large loads stay responsive: an asset can be parsed in the background and awaited without losing the session | `load_async` `wait` `info` `nodes` | `NewVerbTest.test_async_load_and_wait` | delivered | `02_loaded_window` | proven |
| 8.1 | the self test drives the CLI interface for all functionality | `load` `select` `render` `stats` `help` | `PackageEntryTest.test_selftest_flag_forwards_arguments`, `NewVerbTest.test_grammar_lists_the_new_verbs`, `SyntheticSessionTest.test_documented_acceptance_chain`, `ControllerBehaviourTest.test_command_surface_is_complete` | delivered | no frame (reason below) | no frame |
| 8.2 | nothing is reported green that was not measured on the real asset, and an absent asset is loud | `info` `render` `stats` | `AssetGateTest.test_missing_shipped_assets_are_not_green`, `RealAssetTest.test_drawn_real_nodes_render`, `test_cli_empty_session.EmptySessionWireTest.test_the_wire_answers_state_verbs_and_keeps_the_envelope`, `PixelEvidenceTest.test_the_gpu_report_reaches_the_cli` | delivered | `11_saved_render_image` | proven |

Three requirements are only partly answerable through the CLI, and `REQUIREMENT_GAPS`
carries the reason for each, verbatim:

* `1` - the window itself is a ui object; the CLI carries the session and tab state, and the shell itself is covered by GuiLinkageTest.test_offscreen_window_starts_loads_and_closes and by the windowed cases in tests/test_ui_docks.py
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
widget holding a GPU surface. Reading those pngs back gives the requirement 4.3 ramp at the camera
the window actually has: contract 10.38 made each pixel the elevation of its own world ray, so the
gradient is no longer three fixed rows but a pose-relative map, and the tool grades a captured frame
against `atreeviewer.render.background.expected_bytes` for the `view` and `proj` published with it
-- the map with the 10.40 dither on it, which is what the pixel actually holds (worst 1 LSB on a real
1280x800 frame, whose row means run [115, 127, 138] through [87, 102, 115] to [64, 80, 96] and span
46.7 levels). The manifest reports `empty_viewport_gradient.state ==
"gradient"` with presented/requests of 1/1, 2/2 and 3/3 and empty `waiting_on` and `reason` -- the
frame debt is met at every size, which is what contract 10.22 demands of an empty session. The
earlier narrative on this page -- a 1280x701 widget grab, a run that exited 6, and an archived
`01_empty_viewport.png` that was uniform `#0a0a0a` -- described the tree before phase 9. The
baseline has since been re-recorded against the gradient frame, so the size check and the content
check agree instead of one of them freezing the defect the fix removes, and `--allow-offscreen` is
no longer how either row is evidenced (Known limitations). The pixel archive has been re-recorded too:
a visible-desktop run of `tools/visual_acceptance.py --update-baseline` on the shipped
`Tree_Yoshino_Cherry_01_D.atree` (5 889 654 bytes, format 5, 296 nodes, 167 representations, 146
instances) re-archived all five ids `BASELINE_SUBSET` names -- `01_empty_viewport`,
`02_viewport_after_load`, `02_hierarchy_outliner`, `03_selection_single_viewport` and
`09_material_editor` -- under 10.23's desktop condition rather than the `--allow-offscreen` one
(`tools/pixel_baseline`, commit `5d81117`). Three of those ids are asset-free and moved only inside the
masked frame-time row, `09_material_editor.png` came back byte for byte identical, and the outliner and
the selection grab are new pictures of the shipped bytes. The 0.000 mean absolute difference this page
quoted is contract 10.68's measurement over the four ids that subset held when the dock split started
landing inside the call that asked for it; this tree has not re-taken the desktop compare that would
date a replacement figure.

That figure is the 10.68 measurement, not this tree's. Ruling 10.71 says in its own **Not claimed**
that it did not re-grade the archive, and its changes reach the pixels the five shots hold: the
outliner badge, the material editor's two sided label and the status line print `rep ?` or
`not reported` where they used to print a count nobody had taken (`02_hierarchy_outliner.png`,
`09_material_editor.png`), and `has_color` is now raised from the presence of the colour stream
rather than from `any(rgb != 0)`, which changes the opacity gate of a representation whose colour legitimately
stores black. Until the same visible-desktop run is repeated, an all-green archive means "these bytes
matched a tree one ruling older than this one", and the sentence above is history rather than a
result.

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
{"ok": true, "cmd": "wait", "data": {"backend": "core", "pending": false, "state": "ready", "waited_ms": 8.11, "format_version": 5, "nodes": 5, "representations": 9, "mesh_representations": 2, "voxel_representations": 7, "channels": ["vertex_normal", "vertex_tangent", "vertex_color", "uv0", "uv1", "uv2", "uv3", "material_id", "base_color", "world_normal", "roughness", "metallic", "specular", "subsurface_color"], ...}, "ms": 8.35, "err": ""}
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

### Pixel evidence on demand

Contract 10.32 interface 3. Both frame doors, the `render` verb and the facade method the viewport
tab calls, run through one body, `HeadlessController.render` (`atreeviewer/cli/controller.py:3425`),
and that body now takes `pixel_evidence`. The keyword decides whether a frame is only *drawn* or
drawn *and measured*:

| route | draws | pixel downloads | `pixels` block | `readback_ms`, `stats_ms` |
|-------|-------|-----------------|----------------|---------------------------|
| `pixel_evidence=True`, the default: the `render` verb, an offscreen png, `tools/visual_acceptance.py`, every CLI assertion | 1 (2 when attached) | 1 | present | measured |
| `pixel_evidence=False`: the interactive pump, once dev3 names it | 1 | 0 | absent | `null`, `null` |

The default is `True` on purpose, so nothing that asks for a frame today has to change: the wire,
the empty-session suite, the VRAM suite and the acceptance tool still receive the same `pixels`
block with the same keys. A caller opts out by naming the keyword, and the reply then carries an
explicit `"pixel_evidence": false` (`controller.py:3510`) with the two stages it did not run set to
`null` -- contract 9.5's rule that an unmeasured stage is never dressed up as a zero -- and no
`pixels` key at all (`controller.py:3525`). The `rendered` notification still strips the block
(`controller.py:3535`), so the event shape does not change either way.
`FrameEvidenceGateTest` in `tests/test_static_rules.py` is the red-on-break half of this: the reply
has to name the evidence it owes, and a `0` standing in for `false` fails.

For the attached route the door draws the canvas frame first and, only when evidence was asked for,
the offscreen copy second: `draws: 2, attached: true, readback submits: 1` with evidence and
`draws: 1, readback submits: 0` without it, because the attached draw's numbers were going to be
overwritten by the offscreen reply anyway. That is dev2's "one readback per presented frame" note
expressed as a count.

What the keyword buys, on a loaded asset (`default_lz4.atree`, 6323 bytes) at 1280x800 on an
NVIDIA GeForce RTX 4060 Laptop GPU via Vulkan, six interleaved rounds, load witness pair 1.01x and
1.04x stall -- both inside the 1.60 quiet band [cache/tmp/p16_probe2.txt]:

| frame | submit | readback | frame statistics | total (median) | min to max |
|-------|--------|----------|------------------|----------------|------------|
| measured, phase 15's only route | 0.16 ms | 1.05 ms | 54.50 ms | 56.03 ms | 54.89 to 58.15 ms |
| drawn only, the pump's route | 0.23 ms | none | none | 0.73 ms | 0.70 to 0.98 ms |

98.7% of the frame the viewport used to pay (55.30 ms of 56.03 ms) is what the keyword removes,
and 54.50 ms of it -- 97.3% -- is the statistics pass rather than the download. The GPU side did
not move: `submit_ms`, which is `renderer.render()`, is 0.14 to 0.25 ms on both routes, which is
the same conclusion dev2's renderer memo reaches from the device side. These milliseconds are a
report, not a gate; ruling 10.32 says the self test may only gate structure, and the three
structural gates are counts taken with a live probe (`_frame_stats` zero calls on an unmeasured
frame, at most one readback submit per drawn frame, no full-frame numpy entry point inside an
evidence-free frame). Twelve deliberate breaks -- forcing the download back on, claiming the key
always true, putting a `0` in it, reporting a zero `readback_ms`, re-measuring the attached draw,
drawing twice, inlining an `np.median` into `render()`, flipping the default off, letting the
`render` verb opt out, turning the statistics back on for a png, reordering `_json_safe`, running
the statistics on an unasked frame -- each turn at least one rule of `FrameEvidenceGateTest` red, by
name, in cache/tmp/p16_negprobe.txt, and restoring the file turns the class green again with the bytes
verified identical. The empty-session counts a stub renderer sees are in cache/tmp/p16_probe.txt.
The seventh rule of that class is not a frame gate:
`test_json_safe_keeps_the_branch_order_the_reply_line_depends_on` pins the sanitizer every reply line
passes through -- the order it narrows in, that each container branch still recurses, that bytes still
decode as `ascii` with `replace`, and that the docstring which calls the order load bearing is still
there. It pins shape and comment, not new behaviour: this wave adds no reachable byte source, so the
rule's job is to fail the reorder that would one day print `b'x'` on the single ASCII reply line, which
is probe n11 of that log.

Not yet wired, and not this file's to wire: `atreeviewer/ui/facade.py` and the viewport tab belong
to dev3, and the live window only gets the second row of that table once dev3's pump call names
`pixel_evidence=False`. Until then the interactive path still asks for evidence and pays the first
row. The UI keeps the bitmap delivery route: the viewport tab reads the frame back and blits it
itself, which is what keeps a presented frame capturable for the pixel assertions and the CLI
screenshot contract, so the saving here is the statistics pass, not the blit.

### What the HUD reports now

`stats.metrics.last_render_ms`, `HeadlessController.last_frame_ms()`
(`atreeviewer/cli/controller.py:4241`) and the reply's own `ms` used to be one short clock: the
baseline started its timer immediately before `renderer.render()` and stopped it immediately after
(`7471529`, `controller.py:1980`, `1985` and `1988`), so the number was the CPU wall clock of the submit
alone
-- 0.14 to 0.25 ms on a warm device, agreeing with the renderer's own `gpu_ms` to a hundredth -- and
`render_items()`, the pixel download and the whole statistics pass fell outside it. `last_render_ms`
then took `max()` of that and the renderer's figure. That is why a HUD reading "0.2 ms" sat over a
window that moved at a walk: the reading was true of the draw call and false of the frame.

All three now carry one number: the end to end wall clock of the frame this controller produced, timed
from the moment the frame is asked for (`controller.py:3453`, `:3490`).
`tests/test_cli_end_to_end.py:test_frame_surface_reports_measured_numbers` (assert `:3776`) still pins
`last_frame_ms() == payload["ms"]`, so the HUD and the
wire cannot drift apart, and `test_cli_empty_session.py:707` still pins it above zero for a presented
frame.

Included in that number:

- `render_items()`: the visible set for the current selection, its representation and geometry lookups and the
  transform each item carries;
- the renderer resize and target attach/detach bookkeeping, and `set_camera`;
- `renderer.render()` itself, still broken out on its own as `submit_ms` (this controller's wall clock
  around that call, which is what `ms` used to be in full) and as `gpu_ms` (the renderer's own figure for
  it, the number the HUD used to show); on the frames measured above the two agree to within 0.02 ms,
  which is the point -- the draw is not where the frame goes;
- on a measured frame only, the pixel download (`readback_ms`) and the statistics pass
  (`stats_ms`), each timed separately so a reader can see which stage the frame spent.

Excluded, by ownership rather than by oversight:

- the Qt paint and the bitmap blit the ui layer does *after* this returns, and the readback that
  call performs -- `atreeviewer/ui/viewport_tab.py` is dev3's, and it owns the presented frame;
- the transport: reading the command, building the reply envelope and writing the JSON line
  (`atreeviewer/cli/protocol.py`), which is why the envelope's outer `ms` is a different, larger
  clock than the frame's;
- anything the window server does after the blit.

So the HUD number is "what this controller needed to produce one frame", not "what the screen
showed per frame". A frame Qt repaints without asking the controller never enters it, and a frame
this controller draws without a window is still measured in full. Note that
`stats.metrics.last_frame_ms` is a different key from the facade method of the same name: the metrics
field is the renderer's own reading, carried through `ViewerRenderer.stats()` from dev2's side, which
is why it tracks `gpu_ms` rather than `ms`; the facade's `last_frame_ms()` and
`metrics.last_render_ms` are the controller's end to end number. The line format of the HUD
readout is unchanged; only its value moved, and the `05` acceptance state still asserts it is
non-zero rather than a particular size. As with every other figure here, a frame time is stated
with the load witness of the run that measured it.

Two consequences a reader of this page has to hold at once. The reply transcripts quoted further up
are transcripts of the runs they cite, recorded before the clock moved, so their `ms` still shows the
old submit-only width and sits equal to `gpu_ms`; a frame drawn on this tree answers with the wider
number instead [cache/tmp/p16_probe2.txt]. And `docs/CONTRACT.md:515`, the bullet in dev3's section 5
that says the overlay shows `last_frame_ms`, "which is CPU wall clock around submit", was true of the
controller when it was written and is not true of it now -- ruling 10.32 is what moved the clock, the
contract is not dev4's to edit in this wave, and the sentence is flagged here rather than quietly
re-based.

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
assertion list, plus the total against the default 50 second budget of contract 10.8
(60 s hard cap, `--budget` raises only the guard) and the tier block that says which cases
this run did not measure. Above its first case the run also prints the machine condition its seconds
are being measured under -- the start load witness of contract 10.30 -- and after its last suite it prints
the second reading contract 10.31 asked for, labelled `(when the run ended)` or `(when the guard stopped the
run)`, plus the pair line that says whether the machine stayed, got busier or got quieter; the tier block
repeats both numbers beside every recorded one, and a run that could not measure either side records no tier
and says which side is missing. `--full` asks for a 120 s guard of its own by default, because it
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
live offscreen window over asset D, which is where the reader, the worker thread and the
canvas teardown meet), `test_render_debug`'s
`RealAssetOverlayTest` and, until it was retired, `test_ui_app`'s `TestRealAssetLaunch`.
`--quick` (or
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

Measured on dev/4 `40514a5`, fast forwarded onto main `9f178e9` and carrying the contract 10.30 load
witness (`4a5ee27`) plus the contract 10.31 witness pair and cli trims, on CPython 3.13.11, an
NVIDIA RTX 4060 Laptop GPU through Vulkan and
offscreen Qt, with the four shipped assets present. **The delivered run is the default
invocation**: that is the number contract 10.16 signs off on, and the other two tiers are
the same suite with cases removed or added, never the same cases run weaker. Every seconds
figure below now arrives with the machine condition that produced it, read from the witness
pair that run printed, so a slow number on a busy desktop and a slow number in the tier are
distinguishable without re-running anything; the subsection
[The load witness](#the-load-witness) states what that number is and what it cannot say.

| invocation | items | wall clock | condition the seconds were measured under |
|------------|-------|------------|-------------------------------------------|
| `python -m tests.selftest` (delivered, phase 16 wave A) | 806 pass, 7 skip (0 blocked), 0 fail, 0 error | 41.60 s and exit 0, of the 45 s budget, which is the `2026-11-30T17:57:02Z` record this page's per-suite table and its wave A paragraphs quote. Four default-tier runs were taken on the wave A tree and one on the same tree with the baseline controller and static rules restored, and the paragraph under the phase 15 report lists all five as measured, not averaged [cache/tmp/p16_tier1.txt] [cache/tmp/p16_tier_after1.txt] [cache/tmp/p16_tier_after2.txt] [cache/tmp/p16_tier_final.txt] [cache/tmp/p16_tier_before1.txt] | The pair, start -> end, of the four delivered-tree runs: **41.60 s at 1.04x -> 1.52x**, 41.23 s at 1.03x -> 1.34x, 43.15 s at 1.07x -> 1.57x and 41.85 s at 1.90x -> 1.34x -- the last one's start sample above the 1.60 band, so its seconds describe a machine that got quieter while it ran, which is why the 41.60 s pair is the quoted one. The before side of the A/B read 42.38 s at 1.04x -> 1.37x on the same desktop with the `7471529` controller. All five inside the band at the start, none stopped by the guard, nothing else heavy on the desktop but the team's own tool calls |
| `python -m tests.selftest` (delivered, phase 15) | 786 pass, 7 skip (0 blocked), 0 fail, 0 error | 41.26 s and exit 0, of the 45 s budget, which is the `2026-11-30T16:40:41Z` record the phase 15 page quotes and the history the row above replaces; ten default-tier runs were taken for that page and its paragraph reports all ten as measured, not averaged. The phase 14 record this row replaces was 775 pass / 0 fail / 0 error / 7 skip with 42.80 s recorded from six runs (two finished at 41.73 and 42.80 s, three stopped at 45.26, 45.86 and 46.46 s and one wide `--budget 180` probe finished at 156.40 s with 3 fail and 1 error, all four of them child-process cost cases in `test_cli_end_to_end`); that record took one witness sample per run and eleven fewer cases, so it stays history and is not this row's number. Contract 10.29 records four quiet runs of the pre-witness tree at 37.07 to 39.02 s and contract 10.30 records the leader's loaded run of it at 45.77 s | The pair, start -> end, printed by the runs it describes: **41.26 s at 1.19x -> 1.02x**, 41.42 s at 1.07x -> 1.03x, 42.52 s at 1.08x -> 1.76x, 43.56 s at 1.03x -> 1.02x, 43.74 s at 1.04x -> 1.03x and the 46.39 s stop at 1.32x -> 1.67x. Every start reading is inside the 1.60 quiet band (1.03x to 1.32x); four end readings agree with their start (1.02x to 1.03x) and two cross the band after a quiet start, 1.76x on a run that finished and 1.67x on the run the guard stopped -- which is the phase 14 hole of [The load witness](#the-load-witness) closing in the run's own output rather than in a model of the machine. The four before-tree runs read 1.03x, 1.04x, 1.19x and 1.41x at the start and recorded no end sample at all, because that code took none. Same desktop as phase 14, the team's own tool calls running and nothing else heavy; contract 10.30's six-competitor 1.75x and sixteen-competitor 6.22x probes stay in that subsection as the loaded reference points, together with the 51.03x/58.55x reading this phase caught by accident |
| `python -m tests.selftest --quick` | 768 pass, 13 skip (0 blocked), 0 fail, 0 error | 33.07 s recorded, exit 0, of the 45 s budget, the `2026-11-30T16:41:55Z` row. The shipped assets are absent by construction here and the run says so, which is what exit 4 would be for on a run that did not opt out | start 1.45x, end 1.06x, both inside the 1.60 quiet band, median 1.809/1.915 ms, same desktop as the runs above |
| `python -m tests.selftest --full` | 793 pass, 0 skip (0 blocked), 0 fail, 0 error | 62.95 s recorded, exit 0, of the 120 s budget, the `2026-11-30T16:43:01Z` row | start 1.51x, end 1.02x, both inside the 1.60 quiet band, median 1.776/1.748 ms, same desktop |

The phase 15 batch took ten default-tier runs for this page and they are reported as measured, not averaged. The six
on the delivered tree are 41.26, 41.42, 42.52, 43.56 and 43.74 s, each printing 786 pass / 0 fail /
0 error / 7 skip (0 blocked) and exiting 0, and one 46.39 s run stopped at the 45 s guard, printing `the
budget was exceeded, this run fails` with `tiers: default not recorded` and exiting 3 with no case
failed. The four on the `9f178e9` tree this branch was cut from -- the before side of the cli trim, taken
with the same driver and the same shipped guard -- are 44.23 and 45.00 s finished (775 pass, exit 0) and
45.36 and 47.29 s stopped (exit 3; the 45.36 s one measured all 775 cases before the clock ran out). No
case failed or errored in any of the ten. The recorded run that batch's table quoted is the 41.26 s one,
named by its `2026-11-30T16:40:41Z` ledger timestamp; on the wave A tree the ledger's `default` entry is
the `2026-11-30T17:57:02Z` run, and that is the record this page's per-suite table quotes. The ledger order across the batches is worth
stating because it is the mechanic the block below documents: a stop drops the tier, so the 46.39 s stop
printed `default  unmeasured (no recorded run of this tier in .../tier_ledger.json)` until the 41.42 s run
put a record back, and the last writer wins -- both before-tree runs recorded their own 44.23 and 45.00 s
rows between the two batches, and the final finishing run of the delivered tree is what the file holds
now. dev4's local ledger was rebuilt during this phase rather than carried over, so every row in it is
one this phase ran. The case count moved from the 775 this page last recorded because of eleven cases
dev4 added for contract 10.31: two more `LoadWitnessTest` cases in `tests/test_cli_end_to_end.py` (nine
now), five more `LoadWitnessWiringTest` rules in `tests/test_static_rules.py` (ten) and a four-rule
`Phase15CostRuleTest`. Their measured cost is negative: the witness class fell from 495.5, 530.1 and
543.2 ms of case time over seven cases on the before tree to 145.0, 149.3, 153.5, 156.2 and 158.9 ms over
nine cases on the delivered one (153.5 ms in the recorded run), because it now samples the
machine twice in `setUpClass` instead of once per case. The nine new static rules cost 52.6 ms of case time
in the recorded run, which sits inside the spread the same suite already showed on the before tree (472.9,
473.9 and 555.3 ms of suite timer against 416.1, 423.5, 559.1, 583.1 and 636.5 ms here), so this page claims
no static-suite saving: the static group reads 2.54 to 3.09 s across the five finished delivered runs
against its 3 s slice and went over it in the 43.74 s run (3.09 s), the same way the before tree's 44.23 s
run went over it at 3.40 s. Section by section, the trims are
itemised against their own timers below.

Phase 16 wave A takes five more default-tier runs on this branch, reported the same way and not
averaged. Four are the delivered tree: 41.23 s (pair 1.03x -> 1.34x), 41.85 s (1.90x -> 1.34x, the one
run whose start sample was above the band, so its seconds describe a machine that got quieter while it
ran), 43.15 s (1.07x -> 1.57x) and the recorded 41.60 s (1.04x -> 1.52x); every one printed `806 pass,
0 fail, 0 error, 7 skip (0 blocked)` and exited 0, and none stopped at the guard
[cache/tmp/p16_tier1.txt] [cache/tmp/p16_tier_after1.txt] [cache/tmp/p16_tier_after2.txt]
[cache/tmp/p16_tier_final.txt]. The fifth is the A/B: the same tree with `atreeviewer/cli/controller.py`
and `tests/test_static_rules.py` checked back out at `7471529`, printing `799 pass, 0 fail, 0 error,
7 skip in 42.38s` at 1.04x -> 1.37x [cache/tmp/p16_tier_before1.txt]. The case count therefore moved
786 -> 799 -> 806 on this page, and both steps are attributable: the thirteen are dev1's
`test_core_format` 129 to 139 and dev3's `test_ui_app` 75 to 78 carried in from the merged baseline
`7471529`, and the seven are `FrameEvidenceGateTest`. Those seven cost 5 ms of suite timer between the
two sides of the A/B (566 ms against 571 ms, 46 rules against 53), which is inside the spread this
paragraph already reports for that suite, so this page claims no static cost either way. What wave A
changed about the seconds is the per-frame number in [Pixel evidence on demand](#pixel-evidence-on-demand),
not the tier: the four delivered runs span 41.23 to 43.15 s against the baseline run's 42.38 s, which is
the same spread the phase 15 batch showed across its own five finished runs.

The clock did not reproduce the quiet figure of contract 10.29, and this page states the
condition rather than arguing about it: the five finished runs of the delivered tree read 1.03x to 1.19x
at the start, inside the 1.60 quiet band, on a desktop with the team's own tool calls running. One run
stopped at the guard, and that stop is the case contract 10.31 exists for -- it is printed in full, from
`cache/tmp/p15_tier_after2.txt`:

```
  load witness (at the start of the run, before the first case) 1.32x stall (cpu ratio 0.93x, 40 bursts of 20000 iters, median 2.122 ms worst 2.811 ms, wall 87.1 ms against cpu 93.8 ms) -- inside the 1.60 quiet band
  BUDGET EXCEEDED: selftest budget 45.0s exceeded while running suite test_ui_docks
  TOTAL 4 pass, 0 fail, 0 error, 0 skip (0 blocked) in 46.39s of the 45s budget
  load witness (when the guard stopped the run) 1.67x stall (cpu ratio 1.11x, 40 bursts of 20000 iters, median 1.981 ms worst 3.311 ms, wall 86.4 ms against cpu 78.1 ms) -- above the 1.60 quiet band, this run's seconds describe a loaded machine
  load witness pair: start (1.32x stall, 40 bursts, median 2.122 ms, cpu ratio 0.93x), end (1.67x stall, 40 bursts, median 1.981 ms, cpu ratio 1.11x) -- the start sample was inside the 1.60 band and the end sample was above it, so this machine got busier while the run was going
  the budget was exceeded, this run fails

  tiers: default not recorded, this run stopped at the 45s budget, so its case list is a prefix of the tier rather than the tier
    raise the guard with --budget 105 or run the narrower tier
    load witness pair: start (1.32x stall, 40 bursts, median 2.122 ms, cpu ratio 0.93x), end (1.67x stall, 40 bursts, median 1.981 ms, cpu ratio 1.11x) -- the start sample was inside the 1.60 band and the end sample was above it, so this machine got busier while the run was going
```

The same run on the phase 14 tree could only have said `1.04x stall -- inside the 1.60 quiet band` above
its own stop and left the contradiction unexplained, which is the finding contract 10.30 recorded as its
measured limit. Two of the four before-tree runs stopped as well, the 47.29 s stop at a `1.19x stall`
start reading and the 45.36 s stop -- all 775 cases measured, the clock running out after the last suite
-- at a `1.03x stall` one, and neither printed an end sample because that code took none. What did not
change is the meaning of the stop: exit 3, no
tier recorded, `TOTAL 4 pass` -- a guard stop loses `run_suites`' per-suite results and only the four
`steps` rows survive into the item table, the same behaviour the phase 13 record above explains. The
contract 10.30 loaded references stay where they were measured: the 45.86 s stop at 1.75x, taken with six
short-lived CPU competitors dev4 started and killed for the probe
(`load witness 1.75x stall (cpu ratio 0.93x, 40 bursts of 20000 iters, median 1.728 ms worst 3.022 ms,
wall 72.4 ms against cpu 78.1 ms) -- above the 1.60 quiet band, this run's seconds describe a loaded
machine`, guard fired in `test_ui_app`), the 156.40 s run at 6.22x with sixteen of them, which lost four
child-process cases (`GuiLinkageTest.test_offscreen_window_starts_loads_and_closes`
to an 18 s `subprocess.TimeoutExpired`, `GuiLinkageTest.test_exit_after_bounds_the_live_shell` and
`GuiLinkageTest.test_present_application_shell_starts_and_closes` to the same child window, and
`RealAssetTest.test_drawn_real_nodes_render` on `14878.22 not less than 8000.0` of frame
cost), and the two single-sample quiet stops at 45.26 s (1.07x) and 46.46 s (1.04x) that produced the
finding this phase closed. Those four logs are phase 14's and are labelled as such wherever they are
quoted, because none of them carries an end sample. 10.28 is the contract that calls the timing gates a
contention property, and the four lost cases are contention named as contention rather than absorbed as a
threshold. The static pair
reads 2.54 s in the recorded run and 3.88 s in the six-competitor one against its 3 s allocation, so
the band's own threshold moves with the machine too. What phase 8 dispatched to dev3 is paid: the two cases that asserted the status line an empty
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
`--full` run that shared the machine with a second suite during phase 8); it passed in all five finished
default runs of the delivered tree, in the `--quick` run and in the `--full` run taken for this page, and
both guard stops that got as far as the ui suites ran the whole suite green on the way to the cut: the
before-tree 47.29 s stop printed `suite test_ui_app 6596 ms 75 pass 0 fail 0 error 0 skip` and the delivered
46.39 s stop printed `suite test_ui_app 6685 ms 75 pass 0 fail 0 error 0 skip`, each with
`BUDGET EXCEEDED ... while running suite test_ui_docks` after it, and the 45.36 s before-tree run that lost
the clock on the way out printed `suite test_ui_app 6315 ms 75 pass 0 fail 0 error 0 skip` and
`suite test_ui_docks 3526 ms 167 pass 0 fail 0 error 0 skip` [cache/tmp/p15_tier_before1.txt,
p15_tier_after2.txt, p15_tier_before3.txt]; it rides a shared
pre-started child now, so it measures 0.2 ms in the recorded run. No cli, static, core, render,
material or steps case fails in any tier **at a witness inside the quiet band**, and the numbers
below are quoted from the recorded 41.26 s run unless a paragraph names the tree it was measured on.

`--full` now carries its own 120 s guard by default (`FULL_BUDGET_S` in
`tests/selftest.py`, `--budget` still overrides): the delivered run is what contract 10.8
budgets at 50 s, and asking the wider tier to fit the narrower tier's clock would only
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
arrive with the condition that produced them. Contract 10.31 made it a **pair**: a tier run takes the
reading before its first case and a second one when it stops sampling -- at the guard trip when the
guard is what stopped it, otherwise after the last suite -- and prints and records both. The ledger
schema stayed additive: `witness` is still the start reading and `witness_end` joins it with the same
shape, which is why a phase 14 record still reads here. Nothing about the gate changed in that wave: the
guard was still 45 s (contract 10.8 has since moved it to 50 s), `--budget` still only raises it, a stopped
run still exits 3 and still refuses its tier, and no figure in this page is divided by the witness. The
witness explains a number and never cancels one: `LoadWitnessWiringTest.test_the_guard_and_the_exit_codes_are_untouched`
fails the run if the 50 s guard, the 60 s ceiling, the 120 s `--full` guard or any of the five exit codes moves,
`test_the_record_carries_the_witness_and_refuses_without_one` fails it if a default ratio ever
appears in `record_tier`, and `test_the_end_sample_never_buys_the_run_more_time` fails it if the
second reading can move a verdict: `tests/selftest.py` snapshots `budget.exceeded()` into
`over_guard` **before** it takes the end sample, so the stop decision is made and then described.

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
starts and not the tier's own children. The pair is the same bounded workload read a second time, and
`LoadWitnessTest.test_the_two_samples_are_one_workload_read_twice` asserts the two readings carry the
same `digest`, `iters` and `alloc_bytes`, so a number that moved between them describes a machine that
moved and not a test that changed. Measured on the delivered tier, the two readings of the 41.42 s run
cost 70.6 ms and 70.3 ms of wall clock and the two of the 42.52 s run 75.4 ms and 78.3 ms
(`cache/tmp/p15_tier_after4.txt`, `cache/tmp/p15_tier_after5.txt`): about 0.33% of the 45 s budget, and
the only cost the pair adds. A sampling run cut short by its own 0.30 s deadline says so:
`tests/harness.py` builds the shape `N of 40 bursts cut at the 0.30s deadline` for a `truncated`
reading, and `LoadWitnessTest.test_the_witness_measures_a_bounded_deterministic_workload` asserts that
sentence appears whenever a train does come back truncated. The deadline is checked **between** bursts,
so a reading can overrun it: the heaviest condition this phase caught -- a desktop running a second
render process -- printed `15 of 40 bursts cut at the 0.30s deadline` at 51.03x and 368.3 ms of wall, and
`19 of 40 bursts` at 58.55x and 447.1 ms (`cache/tmp/p15_negprobe_trip_broken.txt`). That is why the case
bounds a reading at `WITNESS_COST_LIMIT_S + 0.25` and the pair at `2 * WITNESS_COST_LIMIT_S + 0.5` rather
than at the deadline itself, and why this page now has a printed example of the truncation line. Every
witness line in the tier table below measured its full 40 bursts; the truncated pair above is quoted as
the loaded probe that it is. A run that measured nothing records nothing: `record_tier` refuses the tier
rather than defaulting a missing side to a clean 1.0, which would be a claim that the machine was quiet,
and since 10.31 it names **which** side went missing. What a real break of that gate prints is

```
  tiers: default not recorded, this run measured no load witness at the start of the run, so its 44.00s has no stated condition
    harness.load_witness() returned nothing for the start sample; the guard and the exit code are unchanged
```

Those two lines are what `cache/tmp/p15_negprobe_end_gate.txt` printed after `record_tier`'s refusal was
narrowed back to the start sample alone: with the end sample no longer gating the record the text stops
naming the end, and `LoadWitnessTest.test_a_record_missing_only_the_end_sample_is_refused`,
`test_a_run_without_a_witness_is_refused_and_not_defaulted` and
`LoadWitnessWiringTest.test_the_record_call_site_and_the_refusal_both_state_the_pair` all go red on it.
The `44.00s` is the seconds figure that probe handed to `record_tier`, not a run this page claims
finished. The two remaining clauses -- `no load witness at the start of the run and none when the run
ended` and `no load witness when the run ended` -- are asserted word for word by those same cases, and no
run of this tree printed them, because a live tier either samples both ends or dies before it can write a
record; this page shows the one clause it has a log of. The phase 14 single-sample wording
(`cache/tmp/p14_negprobe_missing.txt`, `this run measured no load witness`) is superseded by this one.
The witness reads no process list, no environment
variable, no CPU count and no directory
listing; `test_the_witness_itself_is_bounded_and_reads_no_environment` asserts that
`load_witness` touches none of `os.environ`, `subprocess`, `cpu_count`, `getloadavg`, `os.listdir`
or `platform.uname` and holds its 0.30 s cost ceiling,
and `test_the_guard_and_the_exit_codes_are_untouched` asserts the same for the 50 s guard, the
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
probe. This phase's ten logged runs of the delivered tree -- six tier runs, `--quick`, `--full` and the two
filtered `--suite static` runs -- print 20 samples between them: the start readings run 1.03x to 1.82x and
the end readings 1.02x to 1.76x, and only three of the 20 sit above the band
-- the 1.67x end of the run the guard stopped, the 1.76x end of the run that finished at 42.52 s, and the
1.82x start of the loaded `--suite static` run whose end reading came back at 1.29x. Each is printed by the
run it describes and none of them moved that run's verdict, because the band labels rather than gates. Two honest limits come with that. First, the ladder is not monotone in this statistic: two,
four and eight short-lived competitors read 1.75/1.21, 1.51/1.60 and 1.27/1.30x, while their median
burst time rose from 1.72 to 2.6 ms -- the second four-competitor shot lands on 1.60x exactly and the
band calls it inside, so a machine carrying an even load is under-reported by the shape of the
statistic rather than by luck -- `stall` catches sporadic preemption and heavy
oversubscription, and it **under**reports a load that is spread evenly enough that no burst is
interrupted, which is why the median is printed beside it and why the band is a label rather than a
gate. That is also why the six-competitor tier run separated at all: the load that stopped it was
sporadic child-process preemption, the shape this statistic does see. Second, one sample described
the start of a run, and dev4 measured the consequence instead of asserting it: the two stopped runs
named above read 1.07x and 1.04x, inside the band, and still cost 45.26 s and 46.46 s, with the twelve
suites they had completed inflated from 31.27 s in the finished 1.06x run to 33.70 s and 38.90 s. A
machine that goes busy halfway through a run showed up in the tier seconds and not in the witness. That
hole is what contract 10.31 dispatched the end sample for, and four runs of this tree show it working
rather than show it plausible:

```
  p15_tier_after2 (stopped at the guard): start 1.32x inside the band -> end 1.67x above it, 46.39s, exit 3
  p15_tier_after5 (finished):             start 1.08x inside the band -> end 1.76x above it, 42.52s, exit 0
  p15_tier_after4 (finished):             start 1.07x inside the band -> end 1.03x inside it, 41.42s, exit 0
  p15_tier2_after5 (the recorded row):    start 1.19x inside the band -> end 1.02x inside it, 41.26s, exit 0
```

The first two are the phase 14 failure mode caught in the act: each of those runs calls its own start
quiet and then, a reading later, says in plain words that the machine got busier while it ran --
`load witness pair: start (1.32x stall, 40 bursts, median 2.122 ms, cpu ratio 0.93x), end (1.67x stall,
40 bursts, median 1.981 ms, cpu ratio 1.11x) -- the start sample was inside the 1.60 band and the end
sample was above it, so this machine got busier while the run was going`. The third and fourth are the
control: the two runs whose readings agree say so instead, `both inside the 1.60 quiet band`, and the
loaded-side verdict the wording knows,
`both above the 1.60 quiet band, this run's seconds describe a loaded machine`, is
printed by the deliberately loaded probe kept in
`cache/tmp/p15_negprobe_trip_broken.txt` line 103 (start 51.03x on 15 of 40 bursts, end 58.55x on 19 of 40,
both trains cut at the 0.30 s deadline). That probe is a delivered-tree run taken with `--budget 8` while a
second render process was running, and it is the wiring-break run whose RED case this section names further
down, so its pair line is printed output from a real run but the run is not a tier and prints no tier row.
All of those lines come from logs under `cache/tmp`
(`p15_tier_after2.txt`, `p15_tier_after5.txt`, `p15_tier_after4.txt`,
`p15_negprobe_trip_broken.txt`).
The opposite direction is printed too, and by accident rather than design: the `--suite static`
run of the delivered tree kept in `cache/tmp/p15_static_pair.txt` line 177 starts above the band and ends
inside it -- `load witness pair: start (1.82x stall, 40 bursts, median 1.883 ms, cpu ratio 0.98x), end
(1.29x stall, 40 bursts, median 1.682 ms, cpu ratio 0.93x) -- the start sample was above the 1.60 band and
the end sample was inside it, so this machine got quieter while the run was going` -- which is the wording for
the mirror image of the phase 14 case, a run whose seconds describe a machine that calmed down. That run
printed 69 pass / 0 fail / 0 error / 0 skip in 4.17 s and exited 0; it is a filtered run, so it is not a tier
and records no ledger row. One wording in that helper has never been printed to a terminal on this machine:
the incomplete-pair sentence at `tests/harness.py:429`,
`the pair is incomplete, so this run's seconds do not have two stated conditions`. No run of the delivered
code can print it, because a delivered run samples both ends and refuses before it can lose one; the wording
is exercised into a test stream instead, by
`LoadWitnessTest.test_the_description_names_the_band_and_never_invents_a_quiet_reading`, which asserts that
`witness_pair_note(reading, None)` says `unmeasured` and never invents the end side's quiet `1.00x`
stall, and by
`test_a_record_missing_only_the_end_sample_is_refused` on the record side. dev4 records that one as asserted
rather than printed. What the pair still cannot say, and does not
claim: the end reading is taken after the last suite returns, so it describes the machine at one more
instant and cannot apportion a slow suite to a busy interval -- between two samples a machine may go
busy and quiet again and both readings will call themselves quiet, and no run of this tree printed that
case. The `--suite static` run above printed the honest opposite instead, a start above the band and an end
inside it, which is what two samples do see; the invisible middle therefore stays a stated limit rather than
an assumed one. Both limits are stated instead of tuned. Neither can turn a machine that was already contended
when a sample was taken into a quiet reading, and no figure in this page is divided by a band label; what
the pair changes is that a machine which becomes busy halfway now prints its own name change above the
stop, next to the number.

Breaking the link is measured, not asserted. Contract 10.30's break stays on the page:
`cache/tmp/p14_negprobe_tier.py` ran the real `--quick` tier with `harness.load_witness` replaced by a
function that returns nothing, and the run printed both halves of the refusal and wrote no ledger at all
(`load witness missing (a tier run records nothing without one: its seconds have no condition)`,
`TOTAL 752 pass, 3 fail, 2 error, 13 skip (0 blocked) in 35.58s of the 45s budget`), reddening five of the
then seven `LoadWitnessTest` cases. Contract 10.31 added four links to break, and each was broken on this
tree with a named rule going red on a message that names the link:

```
p15_negprobe_record_site.txt -- drop witness_end= from the record_tier call site
  FAIL: LoadWitnessWiringTest.test_the_record_call_site_and_the_refusal_both_state_the_pair
  AssertionError: 'witness_end' not found in {'witness', 'budget_s'} : record_tier is called without
  the end sample: ['budget_s', 'witness']                              Ran 10 tests, FAILED (failures=1)

p15_negprobe_trip_sample.txt -- delete the sample the guard-trip branch takes
  FAIL: LoadWitnessWiringTest.test_the_run_samples_the_machine_at_both_ends
  AssertionError: 2 not greater than or equal to 3 : the run takes 2 load_witness() samples; 10.31 needs
  a start sample, one on the guard-trip path and one on the normal finish: lines [980, 1075]
                                                                    Ran 10 tests, FAILED (failures=1)

p15_negprobe_end_gate.txt -- refuse on a missing start sample only
  FAIL: LoadWitnessTest.test_a_record_missing_only_the_end_sample_is_refused
  AssertionError: True is not false : a run with one sample may not report a paired tier
  FAIL: LoadWitnessTest.test_a_run_without_a_witness_is_refused_and_not_defaulted
  AssertionError: 'end' not found in '... no load witness at the start of the run ...' : and which one
  is missing with it
  FAIL: LoadWitnessWiringTest.test_the_record_call_site_and_the_refusal_both_state_the_pair
  AssertionError: Items in the second set but not the first: 'witness_end'
                                                                    Ran 19 tests, FAILED (failures=3)

p15_negprobe_refusal_text.txt -- remove the pair line from the exit-3 refusal branch
  FAIL: LoadWitnessWiringTest.test_the_record_call_site_and_the_refusal_both_state_the_pair
  AssertionError: 0 != 1 : the guard-trip branch no longer prints the pair, so a stopped run states the
  machine once instead of twice (branches: [])                        Ran 10 tests, FAILED (failures=1)
```

Put the four back and the same classes return green together: `Ran 23 tests in 0.489s OK`
(`p15_negprobe_restored.txt`), which is the nine `LoadWitnessTest` cases, the ten
`LoadWitnessWiringTest` rules and the four `Phase15CostRuleTest` rules. One of those breaks is worth
reading carefully, because it is the honest limit of the printed output rather than of the gate: with the
guard-trip sample deleted, a real tier run stopped at a raised-down `--budget 8` still printed a full pair
(`p15_negprobe_trip_broken.txt`: start 51.03x, end 58.55x, `both above the 1.60 quiet band`), because
`main()` falls back to one reading after the verdict whenever the trip branch did not take one. The only
visible difference is that the second line loses its `(when the guard stopped the run)` label -- so the
run's text alone would not have caught that break, the sampling-site rule did, and the intact tree prints
the label for real: the `after2` run above stopped at the **shipped** 45 s guard and printed
`load witness (when the guard stopped the run) 1.67x stall ... above the 1.60 quiet band`. The earlier
contract 10.30 breaks of the same kind are kept in the phase 14 logs: the in-memory missing reading
printed `Ran 7 tests in 0.003s FAILED (failures=3, errors=2)`, a fake clean `1.00` printed
`Ran 7 tests in 0.012s FAILED (failures=2)`, and deleting the `witness=witness,` argument turned exactly
one rule red, `test_the_record_carries_the_witness_and_refuses_without_one` reporting
`'witness' not found in {'budget_s'}`, with the two suites back at `Ran 44 tests in 0.977s OK` when the
line went
back.

The summary itself prints the three tier numbers and the distance between them, case by
case, from `cache/selftest/tier_ledger.json`: every unfiltered run that finishes records
its own measured seconds per case and its witness, and the `tiers` block lists which cases this run did not
measure together with the seconds the other tier spends on them, and since contract 10.31 the witness
part of that line is a pair: `load witness 1.07x stall at the start and 1.03x when the run ended (band
1.60: the machine stayed inside the band), 40/40 bursts, median 1.756/1.752 ms`. A case no recorded run has
measured prints as `unmeasured`, never as zero (contract 9.5); a record that finished without a
witness prints `load witness not recorded with this run (it predates contract 10.30)` rather than a
ratio it did not measure, and a record that carries only the start reading prints `end sample unmeasured
(it predates contract 10.31)`. The last two clauses are asserted by `LoadWitnessTest.test_the_tier_line_prints_the_witness_with_the_seconds`;
no run of this tree prints them, because dev4's local ledger was rebuilt on the 10.31 code and every row
in it now carries the start and end sides of each pair. The rows the ledger holds, as the runs themselves printed
them: `quick 29.90 s, 1179 cases, load witness 1.37x at the start and 1.39x when the run ended`
(`2026-12-21T05:47:13Z`), `default 32.51 s, 1190 cases, 1.23x -> 1.37x` (`05:44:31Z`) and `full 54.12 s,
1198 cases, 1.66x -> 1.53x` (`05:45:28Z`). All three are runs of this tree, taken after the cases that
pinned the shipped bake's counts were retired, and each tier was re-measured rather than carried over from
an older log. All three sit inside the 1.60 band at both ends, printed by the `--quick` run's own `tiers`
block [cache/tmp/q_final.txt]. A fourth run, `--full` at `05:53:47Z`, re-verified the same 1198 pass /
0 fail / 0 error / 0 skip and exit 0 with 54.83 s while both of its witness readings sat above the band
(1.63x -> 1.71x); its seconds are quoted nowhere on this page, which is what 10.30 asks for. The pairs:

* `--full` over the delivered run: **8 extra cases, 11.69 s of case time, 21.61 s of wall clock**, printed
  by the `--full` run's own tier block (`cache/tmp/f_final.txt`), and its case table gives the eight as
  `TierSweepTest.test_every_shipped_tier_loads_and_frames_through_the_cli` 249.8 ms (all four tiers loaded
  and framed through one live CLI session), the three `test_cli_vram_pressure` sweeps
  (`FullSelectionPressureTest` 5768.8 ms, `EvictionChurnSurvivalTest` 2019.4 ms,
  `FullSelectionEvictionTest` 1867.1 ms), the three `test_gates_wired.WholeTreeNamingGateTest` cases
  (1057.3 ms for `test_the_cross_reference_gate_resolves`, 4.8 ms for `test_the_gate_states_its_own_counts`
  and 0.0 ms for `test_no_file_fell_out_of_the_syntactic_scan`, which reads the ledger the other two just
  walked) and `test_material_columns.ElementRangesColumnTest.test_asset_A_columns_agree` 726.5 ms. Three
  of the rows this page listed before are gone: `RealAssetTest.test_other_tiers_load` and both
  `UnboundedCacheControlTest` cases, retired with the shipped-bake counts they asserted. `--full` adds
  coverage, it does not deepen an assertion: no default case gets a weaker body when `--full`
  is off. The phase 14 pair this paragraph quoted (7 extra cases worth 17.95 s against a 66.22 s full run)
  is superseded by the numbers above, which are runs of this tree.
* the delivered run over `--quick`: **11 extra cases and 3.31 s of case time, 2.61 s of wall
  clock** for the current ledger pair (29.90 s quick against the 32.51 s default, as the
  run prints it; the wall clock
  is the noisier of the two numbers, because it also carries the Qt children, and the case-time
  figure is the one that adds up). The 11 are all the shipped asset tier: `FallbackParityTest` (4),
  `RealAssetTest` (4), the
  `GuiLinkageTest` window, the one `TightBudgetPressureTest` case and the `ShippedShapeParityTest`
  replica ledger. That is what exit code 4 is for. The delivered run's own per-case table is where their
  seconds land: `RealAssetTest` 1785.6 ms (1550.2 of it in `test_drawn_real_nodes_render`), the one
  `TightBudgetPressureTest` case 1212.0 ms, `FallbackParityTest` 310.4 ms together, and the `GuiLinkageTest`
  window 2.1 s of child process; a case the recorded run of a tier does not measure prints
  `no recorded default run measures it either` instead of being handed seconds.

The slices that bind are the contract 10.8 re-cut taken on the merged `d1c86f9` tree, which 10.26
restates as the ruling: core 4 s, render 4 s, ui 11 s, cli 20 s, static 3 s and steps 3 s, summing
to 45 s against the 50 s guard the delivered tier answers to. 10.8 keeps that 5 s as slack on the clock,
not an allowance, and 10.8's round-7 paragraph records what a finished run actually costs on `4082ce3`:
54.19, 60.85 and 61.55 s with the harness's own offscreen plugin, and 78.13 s with a real window. Neither
figure fits the sum or the guard, so the numbers below are quoted against the slices as a distribution and
not against a claim that the tier clears them. The older
phase 8 line in the same section (ui 16 s, cli 16 s, steps 2 s) is marked superseded there and
spends nothing here. `test_cli_vram_pressure` is not a separate line: its
default cases are inside the cli figure.

Every dev4 suite is green and no self test row is blocked: no contract member this run depends on
is still owed. The seven default skips are all tier gates, none is an asset gap or a sibling's
debt. The recorded default run measured 41.26 s against the 45 s guard with the pair 1.19x at the start and
1.02x at the end, and all five finished runs of the delivered tree read 786 pass / 0 fail / 0 error / 7 skip
(0 blocked) with exit 0. The ui gain
phase 9 brought is still there and is still dev3's accounting, not a dev4 improvement: `3b2033a`
pre-starts the
shared child processes for the unittest runner as well as for `main()`, which is what took the ui
pair from the 17.39 s this page used to record to 9.06 to 9.97 s across the five finished runs here, and the two `test_ui_app`
failures this page used to carry (the 4.3 and 4.6 dev3 assertions) are green cases now, 75 pass and
0 fail where the phase 8 record had 64 pass and 2 fail. The 44.99 s run, the nine 43.05 to 45.66 s
runs and the 45.08 s budget abort stay in the ledger above as the history of the phase 8 tree; they
are not the delivered number on this one.
One of those nine, the 44.31 s run, carried a `test_static_rules` matrix failure of dev4's own:
the README rows had not yet been regenerated from the map after a case moved. That is why the
requirement matrix above was regenerated from the guard's own helpers (`REQUIREMENT_MAP`,
`_matrix_row` and `_status_cell`) rather than retyped by hand, and the same is true of the two rows
this phase moved from in flight to proven. A run whose `ATREEVIEWER_ASSETS`
points at an empty directory still passes every row it can: re-taken on this tree after the README
re-base, `--suite static` printed `suite test_static_checks 2132 ms 18 pass 0 fail 0 error 0 skip`,
`suite test_static_rules 480 ms 46 pass 0 fail 0 error 0 skip` and
`TOTAL 69 pass, 0 fail, 0 error, 0 skip (0 blocked) in 4.33s of the 45s budget` -- 64 rules across the two
files, 69 rows with the five step rows -- beside the pair the delivered code now owes it, `start (1.03x
stall ... ), end (1.29x stall ... ) -- both inside the 1.60 quiet band`. It then
exits **4** with `NOT GREEN: no shipped asset evidence in this run (exit code 4)`, names
`missing tiers A,B,C,D` with the directory it looked in, and gives both ways forward, which is the
negative case `AssetGateTest` proves from the outside. [cache/tmp/p15_static_gate.txt] The same pair of
files, run with the shipped assets present as the ordinary static gate of acceptance item 4, printed
`TOTAL 69 pass, 0 fail, 0 error, 0 skip (0 blocked) in 4.17s of the 45s budget` and exited 0.
[cache/tmp/p15_static_pair.txt] The wave A tree, that same ordinary static gate re-taken with the
shipped assets present, prints `suite test_static_checks 2102 ms 18 pass 0 fail 0 error 0 skip`,
`suite test_static_rules 515 ms 53 pass 0 fail 0 error 0 skip` and
`TOTAL 76 pass, 0 fail, 0 error, 0 skip (0 blocked) in 4.22s of the 45s budget` beside `start (1.06x
stall ...), end (1.27x stall ...) -- both inside the 1.60 quiet band`, and exits 0: 71 rules across the
two files, 76 rows with the five step rows, the seven extra rules being `FrameEvidenceGateTest`.
[cache/tmp/p16_static_pair.txt] The empty-assets negative case one paragraph above belongs to the phase
15 tree's log; dev4 did not re-take it here and says so rather than carrying its 4.33 s forward.

Per suite, from the recorded 41.60 s delivered run (the ledger's `default` entry timestamped
`2026-11-30T17:57:02Z`, witness 1.04x at the start and 1.52x when the run ended, both inside the
1.60 quiet band but drifting up as the run went on), beside the same suite
timers from the 156.40 s sixteen-competitor probe -- which is contract 10.30's phase 14 log at a 6.22x
single sample, because dev4 did not re-run a sixteen-competitor probe on this tree and says so rather than
carrying the column silently -- against
the contract 10.8 slices the section re-cut at merged `d1c86f9` sets and 10.26
ratifies (core 4 s, render 4 s, ui 11 s, cli 20 s, static 3 s, steps 3 s):

| suite | items | ms, recorded run | ms, phase 14 loaded probe | slice |
|-------|-------|----------------|--------------------------|-------|
| `test_cli_end_to_end` (dev4) | 98 pass, 2 skip | 14889 | 128733 | cli 20 s |
| `test_cli_empty_session` (dev4) | 20 pass | 2301 | 2863 | cli 20 s |
| `test_cli_vram_pressure` (dev4) | 7 pass, 5 skip | 1551 | 1701 | cli 20 s |
| **the cli trio, summed** | 132 rows measured | **18741 (18.74 s)** | 133297 (133.30 s) | **cli 20 s** |
| `test_static_rules` (dev4) | 53 pass | 571 | 434 | static 3 s |
| `test_static_checks` (dev4) | 18 pass | 2528 | 2290 | static 3 s |
| `test_format_synthetic` (dev4) | 31 pass | 97 | 85 | core 4 s |
| `test_core_format` (dev1) | 139 pass | 2342 | 2386 | core 4 s |
| `test_material_columns` (dev1) | 8 pass | 1621 | 1140 | core 4 s |
| `test_channels_synthetic` (dev1) | 27 pass | 124 | 309 | core 4 s |
| `test_render_channels` (dev2) | 81 pass | 1433 | 1517 | render 4 s |
| `test_render_debug` (dev2) | 45 pass | 1424 | 1380 | render 4 s |
| `test_render_voxel` (dev2) | 29 pass | 332 | 344 | render 4 s |
| `test_ui_app` (dev3, a suite this tree no longer has) | 78 pass | 6571 | 6246 | ui 11 s |
| `test_ui_docks` (dev3) | 167 pass | 4029 | 3681 | ui 11 s |
| steps, the four assets and the JSON demo | 5 pass | 1545 | 1752 | steps 3 s |

Three item counts moved since this table last ran. One is dev4's own phase 16 wave A work:
`test_static_rules` 46 to 53 pass is the seven `FrameEvidenceGateTest` rules ruling 10.32 interface 3
asked for. Two belong to the merged baseline `7471529` this branch started from rather than to
measurement noise: `test_core_format` 129 to 139 is dev1's and `test_ui_app` 75 to 78 is dev3's, both
carried in from main. The loaded column's 128733 and 434 ms belong to the 96-case and 37-case
shapes of the phase 14 tree, which is one reason that column is labelled as a log rather than a
comparison. No sibling suite changed count between those two columns beyond those two, and the seconds every sibling row reports moved by 0 to 24% between the two
columns above while `test_cli_end_to_end` moved by 7.4x, because the loaded column is the column
where the Qt and CLI child processes stop getting a core.

The format 5 wave moved the items column wholesale, which the table above does not carry: a default run
of this tree measures 1198 cases -- `test_cli_end_to_end` 125 (1 skip), `test_cli_empty_session` 31,
`test_cli_vram_pressure` 4 pass and 3 skip, `test_static_rules` 58, `test_static_checks` 19,
`test_format_synthetic` 32, `test_core_format` 186, `test_material_columns` 12 (1 skip),
`test_channels_synthetic` 28, `test_render_channels` 124, `test_render_debug` 56, `test_render_voxel` 76,
`test_ui_docks` 281, `test_ui_warmup` 30, `test_fixture_shape` 20, `test_model_strings` 55,
`test_refusal_surfaces` 26, `test_gates_wired` 14 (3 skip), `test_run_audit` 6, `test_cli_draw_cover` 2
and `test_cli_draw_proxy` 5, plus the five steps and demo rows -- with `tests/test_ui_app.py`'s 78 rows
retired rather than redistributed, and the 31 cases that read shipped bake counts off one asset gone with
the assertions they pinned. The seconds columns above stay where the phase 16 record put them.

The same machine, the same command, the two sides of interface 3 side by side, because "what did this
change buy the suite" is a question only a tier can answer: with the baseline `atreeviewer/cli/
controller.py` and `tests/test_static_rules.py` checked back out (46 static rules, no `pixel_evidence`
keyword anywhere) the tier prints `TOTAL 799 pass, 0 fail, 0 error, 7 skip (0 blocked) in 42.38s of the
45s budget` beside `start (1.04x stall ...), end (1.37x stall ...) -- both inside the 1.60 quiet band`,
with the trio at 15052 + 2344 + 1522 = 18918 ms. The delivered tree then ran four times: `TOTAL 806
pass, 0 fail, 0 error, 7 skip in 41.23s` (trio 18622 ms, pair 1.03x and 1.34x), `41.85s` (trio 18606 ms,
pair 1.90x and 1.34x, so the machine was busy when that one started and got quieter), `43.15s` (trio
19508 ms, pair 1.07x and 1.57x) and the recorded run of the table above, `41.60s` with the trio at
14889 + 2301 + 1551 = 18741 ms, pair 1.04x and 1.52x.
[cache/tmp/p16_tier1.txt] [cache/tmp/p16_tier_before1.txt] [cache/tmp/p16_tier_after1.txt]
[cache/tmp/p16_tier_after2.txt] [cache/tmp/p16_tier_final.txt]
Four runs of one tree put the trio between 18.61 s and 19.51 s and the single before-run sits inside
that range at 18.92 s. So interface 3 does not measurably shorten the cli trio, and it does not lengthen
it either; the 0.90 s spread between runs of the identical tree is larger than any gap the before-run
shows, which is exactly what the pair that straddled the band warns a reader about. That is the expected
shape, not a missed saving: the CLI is the one consumer that always asks for evidence, because every
frame the trio draws is a frame an assertion reads, so the work interface 3 takes off the table was never
inside the trio's 20 s. Against the 20.83 s the leader measured on the merged tree, this branch's trio
measures 18.61 to 19.51 s, and none of that movement is attributable to interface 3; what interface 3
buys is the interactive frame of the table above, 55.30 ms of its 56.03 ms, which is not in the cli
slice at all.

Three of the ten default runs whose numbers are quoted on this page stopped at the guard, so their suite rows
are a prefix of the tier and not the tier, and the prefix is where the negative finding lives. The phase 14
logs, kept because 10.31 names them as the failure the pair has to explain, are the model of that: the
45.86 s stop at a single 1.75x reading
had spent core 4.63 of 4 s, render 3.72 of 4 s, static 3.88 of 3 s and the dev4 cli
trio 26.20 of 20 s before `test_ui_app` was cut off; the 45.26 s stop at a 1.07x reading had core 4.74 of
4 s, render 3.74 of 4 s, static 3.57 of 3 s, the trio 21.65 of 20 s and `test_ui_app` complete at 6.66 s,
with `test_ui_docks` cut off; the 46.46 s stop at a 1.04x reading had core 5.02 of 4 s, render 3.96 of
4 s, static 4.51 of 3 s and the trio 25.41 of 20 s, cut off inside `test_ui_app`. The last two are the
finding: the twelve suites all three of those runs and the finished 42.80 s run of that tree measured -- every
row of that table except `test_ui_app`, `test_ui_docks` and the steps row -- cost 31.27 s in the finished
run, 33.70 s in the 1.07x stop and 38.90 s in the 1.04x stop, and the individual rows moved the same way
(`test_cli_end_to_end` 17426 ms to 20826 ms, `test_static_checks` 2221 to 3663, `test_core_format` 2252
to 3068). A quiet-band reading therefore does not promise a finish, which limit two of [The load
witness](#the-load-witness) states from those logs instead of from a model of the machine.

This phase's own stopped runs say the same thing with the pair beside it, and they are printed rather than
inferred. The before-tree run that stopped at 47.29 s on a 1.19x start sample still printed its three cli
rows before the cut -- `test_cli_end_to_end` 20530 ms, `test_cli_empty_session` 3108 ms,
`test_cli_vram_pressure` 1799 ms, a 25.44 s trio against a 20 s slice -- and then
`BUDGET EXCEEDED: selftest budget 45.0s exceeded while running suite test_ui_docks`. The delivered-tree run
that stopped at 46.39 s printed 19318, 2727 and 1740 ms -- 23.79 s of trio -- and died in the same suite, and
it is the run whose pair crosses the band: 1.32x inside it at the start, 1.67x above it when the guard took
the run. The third stop, the before-tree 45.36 s one, is the other shape: it completed all fourteen suites and
775 cases, the trio rows printed 23.97 s, and the clock passed 45 s on the way out, so it prints no
`BUDGET EXCEEDED ... while running suite` line at all -- just `TOTAL 775 pass, 0 fail, 0 error, 7 skip (0
blocked) in 45.36s of the 45s budget`, the single start witness at 1.03x, and the generic prefix refusal,
because the finish sample that would have said more is the code this phase added. On the delivered tree the
same completion path is where `load witness (when the run ended)` prints, which is the label all five finished
runs carry. So the trio is over its slice in every stopped run of both trees,
and the pair is what tells a reader whether the run got quiet on the way out or busy.
[cache/tmp/p15_stop_suites.txt]

Against those slices, using that section's own grouping -- every number below a suite row a run printed, so
the group sums are the sums of those rows -- the recorded 41.26 s run at a 1.19x start and a 1.02x end reads
core 3.50 of 4 s, render 2.94 of 4 s, ui 9.06 of 11 s, static 2.54 of 3 s, steps 1.56 of 3 s and the dev4 cli
trio **21.34 of 20 s**: five of six groups fit and the trio does not. [cache/tmp/p15_group_sums.txt]

The same sum taken off every run this phase logged, so the slice comparison is not made on the friendliest
row -- a group is over when its own run printed over, and the two stopped runs list only what they printed:

| run (total, witness pair) | core / 4 s | render / 4 s | ui / 11 s | cli trio / 20 s | static / 3 s | steps / 3 s |
|---|---|---|---|---|---|---|
| before tree, 47.29 s stop, 1.19x -> none | not printed | not printed | not printed | **25.44** | not printed | not printed |
| before tree, 45.36 s stop, 1.03x -> none | **4.26** | 2.61 | 9.84 | **23.97** | 2.73 | not printed |
| before tree, 45.00 s, 1.41x -> none | 3.72 | 3.14 | 10.44 | **22.81** | 2.92 | 1.64 |
| before tree, 44.23 s, 1.04x -> none | 3.68 | 3.20 | 9.21 | **22.84** | **3.40** | 1.57 |
| delivered, 46.39 s stop, 1.32x -> 1.67x | not printed | not printed | not printed | **23.79** | not printed | not printed |
| delivered, 41.42 s, 1.07x -> 1.03x | 3.33 | 2.91 | 9.56 | **21.19** | 2.55 | 1.55 |
| delivered, 42.52 s, 1.08x -> 1.76x | 3.79 | 3.26 | 9.91 | **20.83** | 2.78 | 1.67 |
| delivered, 43.74 s, 1.04x -> 1.03x | 3.62 | 3.06 | 9.97 | **21.97** | **3.09** | 1.68 |
| delivered, 43.56 s, 1.03x -> 1.02x | 3.65 | 2.80 | 9.81 | **22.47** | 2.89 | 1.62 |
| delivered, **41.26 s recorded**, 1.19x -> 1.02x | 3.50 | 2.94 | 9.06 | **21.34** | 2.54 | 1.56 |

The cli trio is over in all eight runs that measured it, on both trees, which is the finding 10.31 dispatched
the trims for. Nothing else is over on the delivered tree in the recorded run, and two other cells are over
somewhere: static at 3.09 s in the 43.74 s run (against 3.40 s in a before-tree run, so the nine added rules
did not create that) and core at 4.26 s in the before-tree 45.36 s stop (every delivered run reads 3.33 to
3.79 s). The narrow tiers are not comparable in this column -- `--quick` prints 13.38 s of trio because twelve of the
thirteen cases it skips sit in those three suites and `test_cli_vram_pressure` collapses to 0.3 ms there, and
`--full` prints 41.38 s because it runs the seven the default tier leaves out -- so only the default tier
is quoted against the slices, as 10.16 requires.

The tightest slice after this change is still the dev4 cli trio, as it was before it, and 10.31 asked dev4 to
buy seconds back rather than argue about the cut. The two trees were run against each other in the delivered
tier, same command, same shipped 45 s guard, no `--suite` narrowing, because the ruling charges the delivered
number: the before tree (`9f178e9`) printed trios of 22.81 s (45.00 s total), 22.84 s (44.23 s) and 23.97 s
(the 45.36 s run that completed all fourteen suites and still lost the clock), and 25.44 s on the run it
stopped on; the delivered tree (`40514a5`) printed 20.83 s (42.52 s), 21.19 s (41.42 s), 21.34 s (41.26 s, the
recorded run), 21.97 s (43.74 s) and 22.47 s (43.56 s), plus 23.79 s on the run the guard stopped. Three
complete before-tree trios average **23.21 s** and five finished after-tree trios **21.56 s**, so the trims
bought **1.65 s** [cache/tmp/p15_tier_ab_summary.txt, cache/tmp/p15_tier_ab2_summary.txt -- the two batch
drivers that took all ten runs, each with its per-suite rows, witness pair and exit code], and the
per-suite rows moved with them: `test_cli_end_to_end` 18177.6 to 19387.2 ms become
16753.7 to 18428.8 ms, `test_cli_empty_session` 2785.5 to 2976.3 ms become 2298.1 to 2455.0 ms,
`test_cli_vram_pressure` 1677.9 to 1795.5 ms become 1571.7 to 1686.2 ms. **That is not the 18.5 s target**: the
best run this phase printed is 20.83 s, 2.33 s over it, and the recorded run is 2.84 s over. For the history
this page keeps, the trio was 17.16 to 18.37 s across the six phase 10 runs, 20.25 to 22.53 s across the six
finished phase 13 runs, 21.07 and 21.84 s in the two finished phase 14 runs, and 19.44 s in the leader's
merged run at a 1.45x single sample.

For every second this phase took, the fixture, child or sample it came from, each one measured as the same
quantity in a before-tree run and an after-tree run of the delivered tier rather than estimated:

| trimmed | before tree | delivered tree | net in the trio | whose rows |
| --- | --- | --- | --- | --- |
| `LoadWitnessTest`: eight of its nine cases now read the pair `setUpClass` samples once, instead of seven cases each spending a fresh 40-burst sample | class rows 495.5, 530.1, 543.2 ms, no shared sample | class rows 145.0, 149.3, 153.5, 156.2, 158.9 ms **plus** the shared pair the suite timer now carries (140.9 to 153.7 ms) | **0.23 s** (0.37 s off the case rows, 0.14 s of it arriving again as suite residue) | `LoadWitnessTest` class rows and the `test_cli_end_to_end` fixture residue |
| `harness.gpu_adapter_present()` caches a positive answer for the process, so the `test_cli_empty_session` class fixture stops re-enumerating Vulkan | class-fixture residue 2773.3, 2819.2, 2964.9 ms | 2289.0, 2359.4, 2379.0, 2386.2, 2445.8 ms | **0.48 s** | suite timer minus case rows, which is the fixture |
| `PackageEntryTest.test_selftest_flag_forwards_arguments` asks a child to forward `--selftest --list --suite cli` instead of a full `--selftest` | case row 544.5, 555.8, 586.7 ms | 376.7, 385.2, 395.8, 445.2, 494.3 ms | **0.14 s** | one case row inside `test_cli_end_to_end`, child process included |

0.23 + 0.48 + 0.14 = **0.85 s** of the 1.65 s is attributable to those three named changes with the residue
already netted back, and dev4 says what the rest is instead of claiming it: the one before/after line that
moved the wrong way is the `test_cli_end_to_end` residue itself (177.0, 180.7 and 186.5 ms on the before tree
against 291.8 to 337.4 ms on the delivered tree, +0.14 s), which is where the shared witness pair the first row
removes from the case rows reappears, and the remaining ~0.8 s sits in per-case times no phase 15 edit touched
(`GuiLinkageTest` 6352.0 to 7245.4 ms before, 5909.8 to 6476.3 ms after), which is run-to-run movement on a
desktop the team is working on, not a trim. [cache/tmp/p15_class_sums.txt]

What the remaining seconds are, from the recorded run's own rows so the shortfall can be checked against a
print: of its 21.34 s, 3.02 s is class fixture that no case row is charged to (2.36 s of it in
`test_cli_empty_session`, which builds a session and probes the adapter before its first case), and the case
rows are dominated by classes that spend their time in a real child process or a real draw --
`GuiLinkageTest` 6168.3 ms, of which three cases are 5874.7 ms (2082.7 live shell, 2026.6 offscreen window,
1765.4 `--exit-after` bounded shell), one Qt child each; `PixelEvidenceTest` 3121.8 ms, of which 1862.9 ms is
`test_channels_are_mutually_exclusive` (1088.8) and `test_alpha_clip_discards_fragments` (774.1), two GL
programs whose assertion *is* their read-back pixels; `RealAssetTest` 2315.9 ms in that record with
1737.7 ms in
`test_drawn_real_nodes_render`, the case that decodes the shipped asset and paints a
selection through the real upload path (the class holds four cases, not the seven it had before the
count assertions retired with the bake figures they read; on the 2026-12-21 delivered run it is 1785.6 ms
with 1550.2 ms in that same case); `NewVerbTest` 1565.2 ms with 1418.9 ms in `test_debug_layer_grammar`;
`PackageEntryTest` 1430.1 ms, four more children after the one above (320.9 `--cli`, 276.7 `--info`,
273.4 json stdio, 445.2 the narrowed `--selftest`); `TightBudgetPressureTest` 1229.2 ms in that record,
1181.4 ms of it in `test_crossing_the_budget_evicts_and_reports_it`, the 40-upload/35-eviction evidence of
contract 10.27 (that case and its two siblings went with the leaf-row set they pinned, and the class is
1212.0 ms for its one remaining case on the 2026-12-21 run);
`ControllerBehaviourTest` 600.2 ms with 477.8 ms in
`test_a_map_path_that_vanished_still_degrades_without_an_error`; `EnvelopeTest` 592.5 ms in three ~192 ms
one-shot command forms; and the nine `LoadWitnessTest` cases together 153.5 ms. [cache/tmp/p15_trio_classes.txt]

Closing the last 2.33 s would cost one of: deleting or pooling those children, which is what makes their
promises external ones rather than in-process assertions (10.29 answered exactly this question for the vram
classes with no), shrinking the frames whose pixels are the assertion, shortening the window the `--exit-after` case needs
to prove the guard bounds a live shell, or dropping real-asset decode work. dev4 did none of them, so this
page records 20.83 s as the best printed trio of the delivered tree and 21.34 s as the recorded one, still
6.7% over the 20 s the merged ruling keeps, and says plainly that reaching 18.5 s inside the shipped 45 s
guard would cost a behavioural promise, so this phase stops short the way 10.31 tells it to. None of it is new cli product work -- `atreeviewer/**` is untouched in this
phase -- the group is dev4's own, and contract 10.8's rule sends it to the trims named above rather than to
another slice re-cut. What the pair costs the tier, stated on both sides of the trade: the header takes one
sample more than it did (71.6 ms and 72.9 ms of wall clock in the recorded run, against the 68.6 to 72.9 ms
single sample the before tree printed, so +72.9 ms -- 0.16% of the 45 s guard; the five finished delivered
runs print header pairs of 140.9 to 153.7 ms), and the shared `setUpClass` pair lands 140.9 to 153.7 ms in
the `test_cli_end_to_end` residue, while the class rows the seven per-case samples used to pay fell from
495.5-543.2 ms to 145.0-158.9 ms. Net across those three lines the delivered tier is about 0.16 s
*cheaper* than the single-sample tier it replaces, not dearer, and measuring two moments instead of one --
the four `Phase15CostRuleTest` rules are what keep it there.
The cli figure the ruling charges is the sum of the suite timers, not the wall clock,
because the wall clock also carries interpreter start and synthetic asset preparation.

Requirement 8.2 asks for the default self test under 60 s. The worst default run dev4 measured on this tree
at the shipped guard is the 47.29 s before-tree one that stopped -- this phase's three stopped runs cost
47.29, 46.39 and 45.36 s and each exited 3 with no case failed -- so **12.71 s of margin** even there, and on
the delivered tree the stop is 46.39 s, i.e. 13.61 s of margin. The five finished delivered runs land at
41.26, 41.42, 42.52, 43.56 and 43.74 s: **16.26 to 18.74 s of margin** under the requirement and 1.26 to 3.74
s inside the contract 10.8 guard, where the two finished phase 14 runs were 2.20 and 3.27 s inside it and the
two finished before-tree runs 0.00 s (45.00 s, the clock used up) and 0.77 s. The 156.40 s probe is not a counterexample to
that requirement: it is only reachable by raising the guard, which is why its own tier line prints
`under a raised --budget 180.00 rather than the tier guard 45`. On contract 10.29's quiet runs of the
pre-witness tree (37.07 to 39.02 s, the leader's measurements) the same requirement leaves 20.98 to 22.93
s. `--full` runs against its own 120 s budget and is quoted in the tier table above at 62.95 s, which is
above requirement 8.2's 60 s and is not the number 8.2 asks about: 8.2 and 10.16 both sign off on the
default invocation.
The margin arithmetic in this subsection is phase-15 history at the 45 s guard, and two of its sentences
take a stopped run's seconds as a finished cost; contract 10.94 is the rule that makes that reading invalid,
and 10.94's own tables carry the round-7 finished runs of that tier; the dated log that held them is retired.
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
started painting. The measured deltas, case by case, from the recorded 41.26 s run against its before-tree
counterparts (the phase 13 figures this paragraph quoted are kept where they differ, labelled as that
record's): dev4's own
`GuiLinkageTest.test_offscreen_window_starts_loads_and_closes` was bimodal on the phase 13 tree -- 704 ms in
one finished run and 1963 to 2192 ms in the other five -- and no run of this phase reached the fast mode: the
eight default runs that printed a case table put it at 2071.5, 2084.4 and 2195.1 ms on the before tree and
1932.2, 2026.6, 2060.9, 2073.4 and 2148.8 ms on the delivered one (the two runs the guard cut inside
`test_ui_docks` print no case rows), because the offscreen window now paints at
startup and the case
only pays the frame when it lands inside its own wait; its two sibling cases moved the same way
(`test_present_application_shell_starts_and_closes` 1970.8 to 2352.7 ms before, 1852.8 to 2082.7 ms after,
`test_exit_after_bounds_the_live_shell` 1939.1 to 2288.0 before, 1765.4 to 1980.9 after), which is the
cli half of the trio's 1.65 s and is child-process movement, not a trim dev4 claims. the four
live window cases in dev3's `TestProcessExitCodes` are no longer where the ui pair spends its time,
because `3b2033a` pre-starts their shared children and each of the four reads 0.0 to 0.2 ms in the
recorded run (0.1, 0.0, 0.0 and 0.2), while the heaviest `test_ui_app` case is
`TestAsyncLoad.test_a_real_asset_loads_without_the_ui_thread_waiting_for_it` at 717.0 ms -- 709.5 to 838.8 ms
on the before tree, 676.7 to 848.2 ms on the delivered one (that
presentation is exactly what phase 9 pinned those two dev3 cases on), and `test_cli_empty_session`
is 2368.9 ms of evidence in the recorded run, 2298.1 to 2455.0 ms across the five finished delivered runs
against 2785.5 to 2976.3 ms on the before tree: three in-process controllers and one live CLI child, all
drawing the empty
frame through
the single device the process caches, and 2359.4 of those 2368.9 ms is the class fixture rather than a case
row, which is why caching the adapter answer is the second-largest trim in the table above.
[cache/tmp/p15_class_sums.txt]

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
* `RealAssetTest.test_drawn_real_nodes_render` (1686.4 ms in the recorded run, 1667.0 ms in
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
and 49.58 s), the 45.86 s stop of the phase 14 tree and the three stopped runs of this phase (47.29 s
and 45.36 s on the before tree, 46.39 s on the delivered one) are live witnesses of the `3`, each printing
`the budget was exceeded, this run fails`
and `tiers: default not recorded, this run stopped at the 45s budget, so its case list is a prefix
of the tier rather than the tier`, with no case failed.

What `--full` buys, item by item, with the seconds it measured (the same eight rows the `--full`
run's own ledger block lists as the cases the delivered tier does not measure, with the seconds
its own per-case lines print -- the seconds below are the 54.12 s `--full` run taken for this page, the
`2026-12-21T05:45:28Z` ledger row, witness 1.66x at the start and 1.53x when the run ended, 1198 pass /
0 fail / 0 error / 0 skip, exit 0, which prints 0.25 / 2.02 / 1.87 / 5.77 / 0.00 / 1.06 / 0.00 / 0.73 s for the
eight and 11.69 s of case time together [cache/tmp/f_final.txt]). Three of the rows this list carried
before are gone with the assertions they pinned -- `RealAssetTest.test_other_tiers_load`, which decoded
A, B and C in process and compared instance, node and representation counts, and the two
`UnboundedCacheControlTest` cases -- and `test_gates_wired.WholeTreeNamingGateTest` and
`test_material_columns.ElementRangesColumnTest` take their place as the --full tier's eight:
`TierSweepTest` loads all four tiers through the live CLI session, cross checks `info`
against `nodes`, selects a leaf of its `nodes 24` listing, and draws the first node the asset's own
`node draw all` names, after checking the verb handed back as many nodes as its own count claims
(176.9 ms in that run,
which measured loads of 61.4, 61.1, 20.1 and 12.4 ms for A, B, C and D over the retired bake's 1237, 843,
639 and 167 representations, coverage 0.04327, 0.03687, 0.05994 and 0.05652; the `--full` run taken for
this page on 2026-12-21 answers 57.8, 60.7, 14.2 and 10.0 ms of load over 1231, 837, 639 and 167 rows,
with 2361, 1577, 1238 and 294 of each tree's nodes storing geometry, at coverage 0.04492, 0.04816, 0.05157
and 0.05194 of a 128 px frame). What the case
drew before this wave was the first row of its own listing, and that premise came
from the retired format: `nodes 1` answers node 0 on any container, and on format 5 node 0 carries the
coarse proxy row that closes each tree, which stores 0 vertices and 0 voxels and paints nothing behind it
-- all four tiers came back at 0.00000 coverage and the run printed
`tier A frame covered 0.00000 of the frame, expected more than 0.00100 of geometry`. A leaf does store,
but one leaf is one branch's surface rather than the asset -- tier A's leaf 11 covers 0.00012 of the same
frame and tier D's leaf 8 covers 0.00067, both under the 0.001 floor the sweep holds a frame to -- which
is why the frame is now asked of the whole-asset verb's first carrier);
`FullSelectionPressureTest` selects all 2367 nodes of tier A on the shipped 1 GiB cache
budget, which today ends in a stated refusal at 978.9 MiB live and 160 evictions naming representation 15
(five runs of the case print the pressuring frame at 4.37 to 5.54 s, `select 2367 nodes in 0.04 s` and
recovery to 0.05782 coverage over 193 uploads); the recorded run printed 1009.5 MiB live and 354
evictions, then proved the session still draws (10351.2 ms, of which the run prints the pressuring frame
itself at 9.63 s, recovering to 0.05232 coverage over 421 uploads); `FullSelectionEvictionTest` selects
all 296 nodes of tier D under a 2 MiB ceiling and asserts the eviction counters and the
gradient after the clear (this tree: select 0.00 s and frame 1.88 to 2.14 s, 296 uploads, 295 evictions,
824.1 MiB retired, the pressuring frame covering 0.09528; the recorded run printed 3088.1 ms, select 0.00 s
and frame 3.06 s, 291 uploads, 290 evictions,
900.5 MiB retired, the pressuring
frame covering 0.07092);
`EvictionChurnSurvivalTest` rotates 24 node windows over
12 frames under a 256 KiB ceiling (2969.6 ms, `churn survived: 12 frames in 2.96 s, 0 refusals, 288
uploads, 287 evictions and 911.5 MiB retired` in that run; this tree's case prints 2081.1 ms and
`churn survived: 12 frames in 2.08 s, 0 refusals, 288 uploads, 287 evictions, 665.0 MiB retired, 1 entries
/ 0.3 MiB live`, no refusal, the child exiting 0);
The negative control this item used to carry is gone: `UnboundedCacheControlTest` proved that an uncapped
cache grows and never retires, but it did so by naming the leaf rows whose bytes the bake happened to
carry, so it was retired with them and the unbounded behaviour is now only what
`GeometryBudgetContractTest.test_the_environment_override_is_bytes_and_a_negative_value_unbounds` asserts
about the setting itself. What is left of this list means "the
expensive tiers", not "deeper assertions", and the delivered default run keeps every claim it
makes provable inside its guard: the three select-all sweeps stay in `--full` because their seconds
(5.77 s, 2.02 s and 1.87 s on the run quoted above) are what the 50 s guard has no room for, and the
default tier keeps `TightBudgetPressureTest`, which now asserts the bound itself over the head nodes at a
4 MiB ceiling -- the `stats` reply carries the ceiling the environment set, an upload is counted, and the
frame really drew -- for 1212.0 ms of the pressure suite's 1549 ms on the recorded default run. That class
was 1229.2 ms of a 1571.7 ms suite in the 41.42 s delivered run this page used to quote, and its three
eviction cases went with the leaf-row set they drew.
The default tier's 8 skips are exactly the 8 cases only `--full` measures, and none is an asset gap or a
sibling's debt -- each note names the work it waits for (`the churn control is part of the --full tier, 12 frames under a 256 KiB ceiling`,
`selecting every node of tier D under a 2 MiB ceiling costs a couple of seconds in the tier, see the module docstring`,
`the whole tier A sweep is the --full tier, the tight budget case covers it by proxy` for the three
`test_cli_vram_pressure` sweeps, `the tier sweep is the --full tier, the default run answers on tier D`
for `TierSweepTest`, `10.8: the whole tree scan costs 3.3 s, so it runs under --full only` three times for
`test_gates_wired.WholeTreeNamingGateTest`, and `10.8: decoding asset A costs 1.20 s and the default run
answers on tier D` for `test_material_columns.ElementRangesColumnTest.test_asset_A_columns_agree`), and
`--full` runs all eight with 0 skip.
`--quick` never reads the
shipped assets.
Suites are plain `unittest`, pytest is not used anywhere
(`tests/test_static_checks.py` fails the build if it comes back).

A missing GPU driver or adapter is a failure, never a skip, in the pixel suites that
existed before phase 8: `harness.require_gpu` raises and the pixel suites report that the
machine cannot produce the evidence. `tests/test_cli_empty_session.py` is the exception the
phase 8 dispatch asked for: its two drawing classes call `harness.gpu_adapter_present()` in
`setUpClass` and raise `SkipTest` naming that helper and contract 9.4 when no adapter is
enumerated, which costs 16 of the suite's 31 cases on a GPU-less box and leaves the twelve
`EmptySessionPostureTest` cases and the three `FrameReplyDisclosureTest` ones running anywhere
(the exact data refusals, the refusal that built no renderer and touched no device, the adapter-less one line
refusal at both frame doors, the in flight answer, the non-finite camera argument that changes nothing, the
adopted and the failed async load, one refusal costing exactly one error, the empty-session camera move, the
state verbs, the gradient constants, the bad size and incomplete line errors, and the three disclosure rows
that draw against a stubbed renderer). The two policies disagree and dev4 does
not own contract 9.4; on the machine this page measures, which enumerates an adapter, all 31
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
tangents, vertex colors, four UV sets, a multi level local space voxel chain, assembly
space BVH proxies, anisotropic and non unit instance transforms, multi segment
material ranges, non trivial uv bias and scale, brick masks that cross the 19 bit
sign boundary and all 64 blockMax combinations. Output is a few kilobytes and
every file is read back and verified by the writer itself.

| asset | bytes | instances | nodes | representations | bricks | voxels | verts | tris | ranges | materials | uv sets | tangents | colors |
|-------|-------|-----------|-------|----------|--------|--------|-------|------|--------|-----------|---------|----------|--------|
| `default_raw` | 7860 | 3 | 5 | 9 | 15 | 171 | 12 | 16 | 20 | 3 | 4 | yes | yes |
| `default_lz4` | 6323 | 3 | 5 | 9 | 15 | 171 | 12 | 16 | 20 | 3 | 4 | yes | yes |
| `torture_raw` | 7436 | 2 | 3 | 4 | 73 | 201 | 4 | 4 | 63 | 2 | 2 | yes | no |
| `torture_lz4` | 5944 | 2 | 3 | 4 | 73 | 201 | 4 | 4 | 63 | 2 | 2 | yes | no |

`torture_*` carries one brick per blockMax combination, `default_*` carries the
wider attribute matrix. Both are cross read by `tests/test_format_synthetic.py`
against `atreeviewer/cli/_fallback.py`. That file is a test only reference oracle for
the format, not a shipping code path: its own docstring says so, the CLI reaches it
only when `atreeviewer.core` cannot be imported at all, and `stats` reports the live
backend either way. It duplicates dev1's `ARRAY_NAMES` and element sizes on purpose,
and `tests/test_cli_end_to_end.FallbackParityTest` compares the two readers on a real
container down to the values, not the shapes: every element of all eleven arrays, the
brick origin, blockMax, count, occupancy mask and voxel offsets of sampled bricks, the
decoded material name blob, and one voxel representation decoded into positions, indices,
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
contract 10.30 (`LoadWitnessWiringTest`, five rules then): the witness is sampled before the run reports
or discovers anything, `record_tier` is called with it and refuses a tier without one, the printed
tier line names both the witness and the guard the record actually ran under, `load_witness` reads
no environment and no process table and holds its 0.30 s ceiling, and the 45 s guard then shipped, the 120 s
`--full` guard, the five exit codes and the `budget.exceeded()` call the refusal runs through are
still the shipped ones. This phase takes that class from five rules to ten and adds
`Phase15CostRuleTest` with four: the run samples the machine at both ends and says which moment each
reading is, the pair wording names both moments, the record call site and the exit-3 refusal both state
the pair, the end sample never buys the run more time (no `--budget` defaulting, no guard raise, no
retry), a record missing only the end sample has a case and a number of its own, the record still
carries the start witness and still refuses without one, the witness class shares two samples instead of
seven, the adapter probe remembers only a positive answer, the trims removed no case and weakened nothing,
and the forwarded-arguments case forwards a suite filter rather than a full listing. `--suite static` on
this tree prints `test_static_checks 2132 ms 18 pass`, `test_static_rules 480 ms 46 pass` and `TOTAL 69
pass, 0 fail, 0 error, 0 skip (0 blocked) in 4.33s of the 45s budget` -- 64 rules plus the five `steps`
rows, and filtered runs are refused a tier row out loud [cache/tmp/p15_static_gate.txt]. Re-taken on the
wave A tree with the shipped assets present, the same filter prints `test_static_checks 2102 ms 18 pass`,
`test_static_rules 515 ms 53 pass` and `TOTAL 76 pass, 0 fail, 0 error, 0 skip (0 blocked) in 4.22s of the
45s budget` -- 71 rules plus the five `steps` rows [cache/tmp/p16_static_pair.txt]; the seven extra rules
are `FrameEvidenceGateTest`, and cache/tmp/p16_negprobe.txt is the break-and-restore record that shows
each of them notices its own defect.

## Known limitations

Nothing in the CLI is waiting on a sibling any more: the debt table the self test
prints reads RESOLVED for all eight contract members, and the blocked table is
empty. `material <i> double_sided <on|off>` now asserts the accepted write end to
end (`applied`, `readback is True`, the `material list` row going `True` then
`False`, and a frame that still draws at least 0.002 coverage), which is the test
that used to be a blocked refusal. `python -m atreeviewer --exit-after MS` is landed
now, so the blocked row that named it is gone and the default self test reports zero
blocked assertions. What is left is outside files dev4 owns.

* `tests/test_ui_app.py` (owner dev3) was retired on this tree, so the one timing-sensitive
  assertion this bullet existed to report no longer runs in any tier:
  `TestAsyncLoad.test_a_real_asset_loads_without_the_ui_thread_waiting_for_it`. Its own
  evidence line explains the mechanism: it ticks a 10 ms `QTimer` across the decode and
  requires `window_ms // 10 - 2` callbacks to land while the load is still running, so a
  93 ms window must deliver 7 of at most 9 ticks. Two of the eight pre-phase-8 default runs failed
  exactly there (`FAIL 598.4` with "window 93.4 ms, 6 ticks inside
  (expected ~9), 3 after" and `FAIL 473.8` with "window 91.6 ms, 6 ticks inside"), while
  `python -m tests.selftest --suite test_ui_app` passed four runs out of four. Across this phase the case
  printed PASS in the eight runs that reached its line: the five finished delivered runs at `676.7`, `717.0`
  (the recorded row), `799.2`, `808.7` and `848.2` ms, the before-tree 45.36 s run at `709.5` ms, and the two
  narrow tiers at `681.8` ms in the 33.07 s `--quick` run (768 pass, 0 fail, 13 skip overall) and `730.6` ms in
  the 62.95 s `--full` run (793 pass, 0 fail, 0 skip). The `test_ui_app` suite itself reported `75 pass 0 fail
  0 error 0 skip` in all twelve of those runs, including the two the guard cut inside `test_ui_docks`, which
  finished this suite first and print `suite test_ui_app 6596 ms 75 pass` and
  `6685 ms 75 pass` instead of a case table [cache/tmp/p15_stop_suites.txt, and the `suite test_ui_app` line of
  each `cache/tmp/p15_tier*.txt`, `p15_quick.txt`, `p15_full.txt`]. The phase 14
  readings of the same case were 682.0 and 722.9 ms in its two finished runs, 720.8 ms in the 35.29 s
  `--quick` run, 957.7 ms in the 66.22 s `--full` run and 773.0 ms under the 6.22x witness, and its 45.26 s
  stop finished the suite at 6663 ms while its 45.86 s and 46.46 s stops never reached a summary. So this was
  a named risk with twelve green suite observations behind it rather than an observed failure; the
  window itself was never re-timed, and the spread above (676.7 to 848.2 ms for the same code) is the
  size of the movement a 10 ms `QTimer` sees on this desktop. The dropped ticks are GIL scheduling while the controller's decode thread runs,
  and the number of chances to drop one grows with the window, so a fixed tolerance of two
  cannot hold at every decode time. The file is gone rather than fixed, so what is above is the
  measurement record dev3 has to reopen it against; dev4 did not edit it.
* `tests/test_ui_docks.py` (owner dev3) does not carry an intermittent case any more, and this
  page retires the one it used to report:
  `TestHudReadoutMask.test_the_band_covers_the_ink_the_readout_actually_paints` counted accent
  pixels inside the readout band of an offscreen `host.grab()`, and in one of the four default runs
  taken for the phase 10 page the grab came back with none, so the case printed
  `AssertionError: 0 not greater than 40 : nothing was printed where the readout should be` in
  11.5 ms. Contract 10.26 dispatched a deterministic paint and dev3 delivered it in `c95dff5`,
  merged as `b8101e0`: the case now builds its own picture through the suite's `_painted` helper
  with its fixture taking `pumps=0`, so no event loop turn sits between the readout being set and
  the pixels being counted, and `TestHudReadoutMask` reports the suite green. The
  case printed PASS in the ten runs of this phase that reached it -- at 13.3 ms in the recorded run and
  13.9 to 16.4 ms in the other nine (the three finished before-tree runs at 13.9, 14.0 and 15.6 ms, the four
  finished delivered runs at 14.1, 14.4, 15.9 and 16.0 ms, `--quick` at 15.4 ms and `--full` at 16.4 ms) --
  and `test_ui_docks` reported `167 pass 0 fail 0 error 0 skip` in those same ten runs, between 3234 and
  3812 ms of suite timer in the eight finished tier runs, 3482 ms in `--quick` and 4189 ms in `--full`
  [the `suite test_ui_docks` line of each `cache/tmp/p15_tier*.txt`, `p15_quick.txt`, `p15_full.txt`]. The two
  runs of this phase that printed no ui_docks line at all are the 47.29 s before-tree stop and the 46.39 s
  delivered stop, and in both the guard fired *inside*
  `test_ui_docks`, which is the line the phase 14 logs only partly show: their 45.86 s and 46.46 s stops were
  cut off inside `test_ui_app` and never ran this suite, and their 45.26 s stop died in `test_ui_docks`
  without printing its summary line.
  The phase 14 readings of the same case -- 14.3 to 21.0 ms in its two finished default runs, in `--quick`
  and in `--full`, and 15.0 ms under the 6.22x witness -- stay in that tree's logs.
  What 10.28 records in its place is a property, not
  a defect: the module's own `TIME_BUDGET_S` self gate is now 3.8 s and is contention-sensitive, so
  a delivered-tier timing read off a busy machine describes the machine, which is the reading the
  run block above carries -- and that gate belongs to the module's standalone entry point, not to a tier
  row, which is why the `--full` run's `test_ui_docks` timer of 4189 ms sits above 3.8 s with `167 pass
  0 fail 0 error 0 skip` printed and the run exited 0. And the contract 10.31 witness pair is what states,
  in that run's own output, which machine a set of seconds describes at its start and at its end: the
  recorded run says `1.19x stall at the start and 1.02x when the run ended ... the machine stayed inside
  the band`, and the run that lost the guard in this suite says it got busier.
* Phase 9 closed the dev3 items phase 8 dispatched. The two `tests/test_ui_app.py` cases that used
  to fail in every tier -- `TestCanvasLifetimeProbe.test_offscreen_launch_with_canvas_exits_clean`
  and `TestRealAssetLaunch.test_an_untouched_window_reads_as_an_empty_session` -- then pinned the
  windowed posture (a presented gradient frame, `frame_source() == "render_to_target"`, single
  settled, debt and unmet values) instead of the status hint the refusal used to print, and the
  `self.probe_ok` attribute error that turned tolerated rendercanvas exit noise into three `--full`
  errors was replaced by a pure `_exit_noise_findings` helper that `TestExitNoiseClassifier` fed
  with child output on purpose -- the shape contract 10.23 requires of a branch that tolerates.
  That file is retired and both classes with it, so the posture this page can still point at lives
  in `tests/test_ui_docks.py`, whose cases answer `tab.frame_source() == "render_to_target"` off the
  live tab (`tests/test_ui_docks.py:2521` and `:9741`) and assert the idle refusal answers `""`
  (`:2449`).
  `tests/test_ui_docks.py` asserts the same gradient shape (its own double paints a top colour on
  row 0 and a bottom colour on the last row and the tab is checked against that) rather than
  describing an undrawn viewport, so the stale-prose note this page carried is retired with it.
  The bytes of a real frame are not asserted there; `test_render_channels` and 10.38's model own
  that.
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
* The delivered tier is reported with its runs rather than with the comfortable ones, and this phase took
  ten of them. Five finished runs of the delivered tree measured 41.26, 41.42, 42.52, 43.56 and 43.74 s
  against the 45 s contract
  10.8 guard, 786 pass / 0 fail / 0 error / 7 skip (0 blocked) each and exit 0 each, at load witness
  pairs 1.19x -> 1.02x, 1.07x -> 1.03x, 1.08x -> 1.76x, 1.03x -> 1.02x and 1.04x -> 1.03x; one delivered-tree
  run stopped at the guard at 46.39 s on a pair of 1.32x -> 1.67x and exited 3 with
  no failed case and its tier refused; and the four before-tree runs this phase took for the cli comparison
  read 44.23 and 45.00 s finished (775 pass, exit 0) and 45.36 and 47.29 s stopped (exit 3, one of them with
  all 775 cases measured), each carrying a start sample of 1.03x, 1.04x, 1.19x or 1.41x and no end sample at
  all, because that code took none. That mix is the finding of the phase rather than a nuisance to average
  away: the stop whose pair crossed the band is
  exactly the case the brief asked to be distinguishable from a tree regression, and the finished run whose
  end sample crossed it -- 42.52 s at 1.08x -> 1.76x, tier recorded, guard respected -- is the same shape seen
  from the other side, a tier that fit its clock on a machine that got busier while it ran.
  The phase 14 record this row replaces -- two
  finished runs at 41.73 and 42.80 s at witnesses 1.05x and 1.06x, three stops at 45.26, 45.86 and 46.46 s
  at witnesses 1.75x, 1.07x and 1.04x, and one `--budget 180`
  probe finished at 156.40 s at 6.22x that exited 1 with four child-process cases lost -- is that tree's
  history, one sample per run, and its two quiet-band stops are the limit the section above states from those
  logs rather than from a model.
  The phase 13 record this page carried -- six finished runs at 40.72,
  41.05, 42.17, 43.55, 44.06 and 44.91 s (763 pass / 0 fail / 0 error / 7 skip each) and four stops
  at 46.33, 46.41, 48.11 and 49.58 s, each exiting 3 with its tier refused -- was taken before any
  run stated its condition, and stays that tree's history. Contract 10.29 records the pre-witness tree at
  37.07 to 39.02 s with nothing
  else on the machine and contract 10.30 records one loaded run of it at 45.77 s; the 41.26 s record this
  page quotes -- the `2026-11-30T16:40:41Z` ledger entry, the last finishing delivered run dev4 took -- is
  2.24 to 4.19 s above the leader's
  quiet range and 4.51 s below his unraised loaded one, this page calls the difference the load it
  measured rather than a regression in the tree, and the pair 1.19x -> 1.02x beside the number is what makes
  that claim checkable instead of merely asserted: the five finished delivered runs span 41.26 to 43.74 s on
  end readings of 1.02x to 1.76x, so the spread sits with the machine rather than with one case. It is also why the static pair alone reads 3.88 s
  against its 3 s slice in the phase 14 1.75x run while the same two files read 2.54 s in the recorded run.
  In the recorded run five of six
  groups fit their slice (core 3.50 of 4 s, render 2.94 of 4 s, ui 9.06 of 11 s, static 2.54 of
  3 s, steps 1.56 of 3 s) and dev4's own cli trio does not (21.34 s of 20 s in the recorded run, 20.83 to
  22.47 s in the other four finished delivered runs, 23.79 s in the run the guard stopped, against 22.81 to
  23.97 s on the before tree and 133.30 s at the 6.22x witness), where the phase 8
  record was over on two of them (ui
  17.39 s of 16, cli 17.54 to 17.96 s of 16). The wave A recorded run of this branch,
  `2026-11-30T17:57:02Z` at 41.60 s with the pair 1.04x -> 1.52x, reads differently and has to be
  stated as measured rather than folded into the sentence above: the cli trio fits its slice on this
  tree, 14889 + 2301 + 1551 = 18741 ms of 20 s, and the group that does not is now static at
  2528 + 571 = 3099 ms of 3 s. That overage is `test_static_checks` at 2528 ms, not the seven new
  rules: the same run's `test_static_rules` row reads 571 ms where the before-tree run of the same
  tier read 566 ms, and the two files alone print 2090 + 515 = 2569 ms inside the slice
  [cache/tmp/p16_static_pair.txt]. The other groups of the recorded run are core
  97 + 2342 + 1621 + 124 = 4184 ms of 4 s, render 1433 + 1424 + 332 = 3189 ms of 4 s, ui
  6571 + 4029 = 10600 ms of 11 s and steps 1545 ms of 3 s [cache/tmp/p16_tier_final.txt]. Four runs
  of the wave A tree put the trio at 18.61, 18.62, 18.74 and 19.51 s and the one run of the baseline
  controller in the same tree at 18.92 s, so two things are true at once and neither is a saving this
  branch may claim: interface 3 did not move the cli trio, and the trio's distance from the 20.83 s
  the leader measured on the merged tree belongs to the desktop and the merged baseline, not to
  anything dev4 changed here. What interface 3 does move is the interactive frame, and that is a
  number the cli trio never spends [cache/tmp/p16_probe2.txt]. The history still matters: the nine phase 8 default
  runs measured 43.05, 44.31, 44.67, 44.95, 44.99, 45.08, 45.20, 45.51 and 45.66 s, four of them
  over the guard, and all four were honest -- the 45.08 s run printed
  `BUDGET EXCEEDED: selftest budget 45.0s exceeded while running suite test_ui_docks`, never ran
  that suite, exited 3 and refused to record its tier; the 45.20 s and 45.51 s runs printed every
  case and then `the budget was exceeded, this run fails` with `tiers: default not recorded`; the
  45.66 s run was the pre-fix `steps demo` shape (`ReplyError: no reply to 'render 64 64 ...'
  within 0.6s`) that giving the demo child its own `DEMO_CHILD_BUDGET_S` removed. Requirement 8.2
  asked for under 60 s and every default run of this pass met it or was stopped by the narrower
  guard before 60 s -- the 47.29 s stop by 12.71 s and the worst finished run (43.74 s) by 16.26 s,
  as the paragraph above works out; the open question is no longer which group grows past its figure
  next, because on this machine the cli trio already has -- and what phase 15 changed on top of phase
  14 is that a reader can now tell, from the run's own output, how much of any of these seconds is
  the tree and how much is the desktop at each end of the run rather than only at its start: the
  46.39 s stop printed `1.32x -> 1.67x ... this machine got busier while the run was going` and the
  42.52 s run that finished inside its clock printed the same sentence on an end sample of 1.76x, so
  a stop and a finish can now be told apart by the pair instead of by the total.
* Everything contract 10 froze on the render side has landed and is measured rather
  than skipped: `set_voxel_backend`, `set_debug_layers` with its source and
  selection, `attach_target` and `detach_target`, and the iterable `MaterialTable`
  inversion. The hardware and compute silhouettes agree, each of the six overlay layers
  changes the frame, and `render_to_target` reports measured coverage, so none of
  those verbs is grammar-only coverage any more.
* Selecting every node of tier A (2367 nodes over 1231 representations) is still refused by the
  device, now as a stated error instead of a dead process: `select` of all 2367 nodes
  answers in 0.03 s, `render 256 256` answers
  `geometry upload failed for representation 15: GPUValidationError: ... Not enough
  memory left.` after 6.68 s in process and after 4.37 to 4.60 s in the child the suite drives,
  `stats` shows the shipped 1 GiB budget engaged (160 evictions
  at the refusal, 978.9 MiB live against the 1024 MiB budget, 33 entries and 2584.0 MiB retired),
  and the same suite run prints the frame the session draws after the refusal at 0.05782 coverage
  over 193 uploads with the child alive. An earlier phase quoted 3.09 GB retired over
  67 entries for the same refusal, and the recorded `--full` run of the retired bake printed
  354 evictions, 1009.5 MiB live, 421 uploads and a 0.05232 recovery coverage; this tree's `stats`
  prints the retired bytes and the entry count, which is where the two figures above come from. The bound limits the
  *cache*, not the allocations still in flight: the driver runs out while the cache is legally
  sitting on its ceiling after already retiring several times the ceiling on the way (the tier D
  eviction case in the same run retires 824.1 MiB against a 2 MiB budget where that record printed
  900.5 MiB),
  so eviction alone does not return the memory. For
  dev2, with numbers: `tests/test_cli_vram_pressure.FullSelectionPressureTest`.
* Byte budget and cross frame reuse interact in a way only dev2 can settle, so the probe
  states both halves as measured facts. With `ATREEVIEWER_GPU_CACHE_BYTES=-1` a repeated
  8 node selection of tier D is served from the cache: over three frames the counters end at
  `geometry_cache_hits` 16 against `geometry_uploads` 8, `geometry_cache_entries` 8,
  `geometry_evictions` 0 and 928000 live bytes on this bake (the `--full` run taken for this
  page printed 5504720 for the same counters). Under a 4 MiB ceiling the same shape of selection reports `geometry_cache_hits`
  0 and re-uploads every frame (this tree: three frames over 25 uploads and 24 evictions at 0.00163
  coverage each, and the single frame line reads 33 uploads, 0 hits, 25 evictions and 928000 bytes live
  at 0.05393; that run printed 48 uploads, 43 evictions and 3862784 bytes live), although the same ceiling's eviction case ends a frame with
  1 entries and 4.2 MiB resident, against 5 entries and 3.7 MiB there. Reuse appears to stop entirely once eviction starts instead of
  degrading to the resident subset. The pressure suite therefore asserts growth, bounds and
  survival under pressure and reuse only where the budget cannot interfere, so a future fix
  is not pinned to today's behaviour.
* Under a deliberately tight ceiling, eviction itself never kills the session: no route
  found so far produces exit 127 or a traceback on stderr. `select` of every node of a
  real asset at a 2 MiB budget answers, `stats` reports nonzero `geometry_evictions` and
  `geometry_evicted_bytes`, and the frames before and after are correct. Both `--full` cases were
  re-run on this bake: all 296 nodes of tier D under a 2 MiB ceiling drew 0.09528 of the
  frame with 296 uploads, 295 evictions and 824.1 MiB retired, and the frame after the clear is
  the gradient (`FullSelectionEvictionTest`, pressuring frame 1.88 to 2.14 s; the recorded run
  measured 291 nodes, 0.07092, 291 uploads, 290 evictions and 900.5 MiB retired in 3.02 s). The
  churn control rotates 24 node windows
  over 12 frames under a 256 KiB ceiling, 288 uploads and 287 evictions and 665.0 MiB retired
  without a single refusal, the child exiting 0 (`EvictionChurnSurvivalTest`, 1.96 to 2.08 s of
  frames where that record printed 911.5 MiB retired in 2.85 s). The
  25.9 GB the retired suite header quoted for asset A (1574331 voxels and 1916340 triangles if
  nothing were ever retired; the shipped container reads 1018516 voxels and 1916371 triangles) is
  a sizing, not a printed counter, so this page quotes the eviction bytes. Both are
  `--full` cases; the delivered default tier keeps `TightBudgetPressureTest`, which asserts
  the bound itself rather than a bake's byte figures (the `stats` reply reports the 4 MiB
  ceiling the environment set, an upload is counted, and the frame over the 8 head nodes
  really drew). The remaining bound is
  dev2's: the cache cannot retire the entry the current frame is drawing, so a single
  representation larger than the ceiling stays resident until the frame ends, which this tree
  prints as `one 8379304 byte entry sits above the 2097152 byte ceiling (live 8379304, entries 1)`
  beside `1 entries / 8.0 MiB live`, where the recorded run printed `1 entries / 4.2 MiB live`
  against the same 2 MiB ceiling.

