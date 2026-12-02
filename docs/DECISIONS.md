# ATreeViewer confirmed decisions

Recorded by the project manager after the requirement clarification round.
These answers override any earlier assumption in a member brief. CONTRACT.md was
amended where an answer changes a public API.

| # | Topic | Decision | Consequence |
|---|-------|----------|-------------|
| 1 | Voxel render path | Implement **both** backends, switchable: box expansion through the triangle pipeline, and a GPU compute voxel rasterizer | `render/voxel.py` (hardware) and `render/voxel_compute.py` (compute) behind one `voxel_backend` switch; default `hardware` (the name was `boxes` until decision 29) |
| 2 | Compute rasterizer fidelity | Middle tier: per-screen-cell voxel writes in compute, plus basic cluster and node culling, indirect draw. No 4-layer depth buffer, no HZB occlusion, no UE stencil tricks | Needs `render/shaders/voxel_compute.wgsl`, a color/depth cell buffer, and an indirect draw argument buffer |
| 3 | LOD selection | Fully manual. What the dropdown picks is what is drawn. No screen-space error culling | Renderer must not drop clusters by `lodError`; keep the field in the uniform for future use |
| 4 | Hierarchy graph content | BVH node tree (`PackedNode` order, node 0 root), leaf vs internal, `mipLevel`, `lodError`, instance/part id, representation count | dev1 must expose children/mip/lodError per node; no USD part-tree view |
| 5 | Multi selection | Additive: every selected node keeps its own representation choice and is drawn | Selection state is a map `node -> RepresentationId` |
| 6 | Tab container | `QDockWidget` based: dock up/down/left/right, stack, float, detach | dev3 `dock_manager.py` |
| 7 | Layout modes | Four presets `tabs` / `split_h` / `split_v` / `grid` plus free manual dragging | `MainWindow.set_layout_mode` |
| 8 | Representation dropdown | Anchored inline next to the selected node in the graph | Implement as a viewport overlay widget or `setIndexWidget` on the node item; must stay reachable when the node scrolls |
| 9 | Graph stack | `QGraphicsScene` / `QGraphicsView` | Wheel zoom anchored at cursor, middle drag pan |
| 10 | Channels | Mutually exclusive single channel, `shade` is the default | One uniform int, no channel stacking. Superseded by decision 30: fourteen channels in two groups, `vertex_normal` is the default |
| 11 | UV channels | `uv.x` to red, `uv.y` to green, multiplied by a checkerboard from `fract(uv*N)` so overlaps and stretch read clearly | Document `N` as a constant; UV1..UV3 use the same formula |
| 12 | Vertex color | Switchable sub-mode: `raw` (RGBA as stored) and `semantic` (A is NDF anisotropy, shown separately) | New uniform field + CLI/UI control |
| 13 | Texture association | Never guess. BC and N maps start empty and are user assigned | No filename heuristics in `materials.py` |
| 14 | Alpha clip scope | Only on channels that sample a material map (`base_color`, `detailed_normal`). Normal, tangent, color and UV channels ignore clipping so they stay fully visible | Shader branch keyed on channel id. Superseded by decisions 30 and 33: keyed on the group and the shading model, not on the map |
| 15 | Two sided | Per material toggle. Name containing `twosided` (case insensitive) defaults to double sided, others cull | `MaterialParams.double_sided` |
| 16 | Theme color | `#00E5A0` on black and white, all corners square | `ui/theme.py` |
| 17 | Mouse bindings | Middle button is pan in both tabs. Wheel is zoom in both. Left is pick in the graph and orbit in the viewport. Right button opens a context menu. `Alt` + left is a pan fallback | dev3 owns bindings, dev2 owns camera input |
| 18 | Initial camera | Fit the asset bounds, up axis `+Y`, target = bounds center, distance = diagonal * 1.7 | `OrbitCamera.fit` |
| 19 | Idle stop | Stop requesting frames 400 ms after the last change of camera, selection, channel, material or size; menu switch to force continuous render; overlay reports idle | dev3 drives, dev2 must keep the last presented frame intact |
| 20 | Render time metric | CPU wall clock around submit, single last-frame value, no moving average required | `ViewerRenderer.last_frame_ms` |
| 21 | Missing attribute coverage | `tests/fixtures/synth_atree.py` writes valid `.atree` files carrying tangents, vertex colors, 4 UV sets and 3+ materials | Also cross checks dev1 parser against a known-good byte layout |
| 22 | Self test rendering | Must run real GPU offscreen rendering with pixel assertions; an unavailable driver is a FAIL, never a SKIP | dev2 harness plus dev4 end to end |
| 23 | CLI shape | `python -m atreeviewer.cli --json-stdio`, one command per line, one JSON object per line; `--command` for one shot | `HeadlessController` is the single facade for GUI and tests |
| 24 | Dependencies | Global `pip install lz4` approved and done; `pytest` not installed, tests use `unittest` | `lz4` is a hard dependency in `pyproject.toml` |
| 25 | Python 3.10 gate | Static AST gate `ast.parse(..., feature_version=(3, 10))` over every `.py`, no real 3.10 interpreter on this machine | Already in `tools/check_py310.py` scope |
| 26 | Files per window | One `.atree` at a time; loading a new file replaces the current one and keeps the layout | No multi-file mixing |
| 27 | Loading strategy | Background thread for read and inflate, UI never blocks, graph appears first from nodes only, cluster geometry decoded lazily and cached | dev1 lazy cache, dev3 worker thread and progress state |
| 28 | Debug overlays | Full layer set in the viewport: BVH box wireframe, LOD sphere, per-cluster bounds, mip level labels, voxel grid hint, selectable-node highlight, each independently toggleable | New renderer line/point pass in dev2, toggle UI in dev3, `debug` command in dev4 |
| 29 | Voxel backend name (user ruling, after the first round) | `boxes` becomes `hardware`: both backends draw boxes, so the pair must be named by the rasterizer, not the shape. `compute` keeps its name. No `boxes` alias | `channels.VOXEL_BACKEND_NAMES` is `("hardware", "compute")`, protocol grammar and CLI refusal follow it, docs and tests follow; see CONTRACT.md 10.37 |
| 30 | Channel universe (user ruling, phase 17) | Two groups: vertex `Normal`, `Tangent`, `Color`, `UV0`..`UV3`, `Material` (one random colour per material), and material `Base Color`, `World Normal`, `Roughness`, `Metallic`, `Specular`, `Subsurface Color`. `Shade` is deleted and no `Lit` channel is added | `channels.CHANNEL_CODE` 0..13 mirrored by `common.wgsl` `CH_*`, `material_id` ramp, tests pinned by `ChannelAbiPinTest`; see CONTRACT.md 10.41 |
| 31 | Vertex outputs may be hidden, material channels may not | A channel the loaded model has no data for is absent from the dropdown; the six material channels are always offered because they evaluate the model rather than sample a texture | `available_channels` filters the vertex half only, `map_presence` answers the map question the hiding used to imply |
| 32 | One Load Material door | Save Preset and Load Preset buttons removed; one button applies a `.T3D` material instance to the **selected** row, session only, with nothing written back to the `.atree` or the `.T3D` | `MaterialEditor.load_material_file` over `controller.load_material` and `core.t3d`; the row records `source_material`; `MaterialTable.save_preset`/`load_preset` stay as core API with no widget path. Decision 13 still holds: a map path comes from a file the user chose, never from a filename guess |
| 33 | Full parameter set for the two Megaplant models | Every parameter the reference materials expose to a visualisation is editable and reaches the shader; the two models are ported without clipping, so a leaf keeps the authored silhouette | `core.materials.PARAM_SPECS` (18 specs), `MODEL_LEAVES`/`MODEL_TRUNK`, a 256 byte `Material` record with `MATERIAL_SLOTS`/`MATERIAL_DEFAULTS` pinned against the WGSL struct by `MaterialAbiPinTest`; parameters with no equation in the viewer are dropped from the render and listed under `ignored` in the reply |

## Environment facts that changed after the briefs were issued

- `lz4 4.4.5` is now installed into the Python 3.13 global environment, so
  `atreeviewer._deps.ensure_lz4()` succeeds through a plain import. Keep the
  fallback branch, do not delete it.
- `pytest` remains absent by decision. Only `unittest` and `tests/selftest.py`.

## Deferred to phase 2 because the first round was already dispatched

Items 1, 2, 12, 14, 15, 17, 19, 28 arrived after the engineers started and were
not in their original briefs. They are additive at the interface level, so the
phase 1 output is not wasted; phase 2 assigns the compute voxel backend, the
debug overlay layer set, the vertex color sub-mode, the alpha clip narrowing,
the two sided default and the extra CLI verbs.
