# ATreeViewer architecture

Owner: dev1 for `atreeviewer/core` and this document. The interface contract in
`docs/CONTRACT.md` is binding; this file explains why the code is split the way
it is and where the seams are.

## 1. Layering

    cli/            headless facade, JSON line protocol            (dev4)
      |
    ui/             Qt widgets: docks, graph, editor, viewport     (dev3)
      |
    render/         wgpu device, buffers, passes, channels         (dev2)
      |
    core/           .atree parsing, decoding, data model, camera   (dev1)

Dependencies point downward only. `core` imports numpy and the standard library
and nothing else: no Qt, no wgpu, no rendercanvas, and it never reads a GUI
concept. That is what lets the CLI drive a full load, decode and camera update
in a process without a window, and what lets `tests/test_core_format.py` run in
seconds.

`ui` may hold `render` objects and call `core`. `render` consumes `core` types
(`Geometry`, `AtreeResource`, `MaterialTable`) but must not import `ui`. `cli` is
the only place that may construct a QApplication, and only for the GUI launch
path.

## 2. Core modules

    container.py   bytes to arrays
    decode.py      arrays to numbers
    model.py       numbers to meaning
    resource.py    the object that ties them together and caches
    materials.py   viewer state that is not in the file
    camera.py      interaction state that is not in the file
    errors.py      the exception vocabulary

`container.py` knows the file: the 168 byte header dtype -- its last four bytes
are an unused tail with no documented meaning -- the eleven element sizes, the
array table, lz4 framing, the strided attribute dtypes. The payload is eleven
arrays, in the order of `container.py:ARRAY_NAMES` `:62`, with the element sizes
of `container.py:ARRAY_ELEMENT_SIZES` `:85` -- `(1, 52, 76, 4, 56, 12, 64, 12, 4, 20, 1)`:
material names 1, instances 52,
nodes 76, voxel representation indices 4, representations 56, material ranges 12,
decode infos 64, mesh positions 12, mesh indices 4, bricks 20, attributes 1. Two
of those are read wrong often: the mesh positions entry counts vertices of 12
bytes each, and the attributes entry counts bytes. It validates the header and
hands back numpy views. It never interprets a bitfield.

One version is read: `container.py:SUPPORTED_FORMAT_VERSIONS` `:38` holds `(5,)`,
and the bundled reader keeps its own copy in `cli/_fallback.py`. An asset carrying
any other version is refused, not downgraded: there is no compatibility branch and
nothing that turns an old file into a current one. The refusal names both numbers
(`container.py:validate` `:325-336`) so a stale asset is not mistaken
for a truncated header. The header's shape is not the discriminator either: eleven
counts and a fixed element-size table can describe a payload this build does not
read, so the version field alone is the gate and `docs/FORMAT.md` is the byte level
authority for the table.

`decode.py` knows the math: bit reversed brick masks, the 19 bit signed origin,
octahedral normals and tangents, UV dequantization, RGBA normalization, voxel
centers, material range expansion. Every function takes and returns numpy
arrays; none iterates in Python. It has no knowledge of files or of the
hierarchy, which is what makes it testable against hand computed bit patterns.

`model.py` knows the tree: which node is a leaf, which representations a
node carries, which space a representation lives in, and the `Geometry` and
`RepresentationId` types everything else passes around. Three rules decide
how much the walk may assume. An owner comes from the node table only --
`voxelIndexOffset` and `voxelIndexCount`, `instanceIndex` and
`meshRepresentationIndex` -- never from the shape of the index array, because a
ladder that 260 leaves share describes a source mesh, not a node
(`docs/CONTRACT.md` 10.85). A node's list is the stored order, finest voxel
first with the mesh appended last, so neither end of it carries a meaning
(`docs/CONTRACT.md` 10.79). And the two ends of a ladder are read by
`lod_error` value through `finest_voxel` and `coarsest_voxel`, ties broken
by the smallest LOD index, which are the only places a representation may be
selected at all (`docs/CONTRACT.md` 10.80, 10.81).

`resource.py` is the facade. It loads, keeps the payload buffer alive so the
views stay valid, builds the `HierarchyIndex` once, and caches one decoded
`Geometry` per representation.

Two helpers exist because the file format cannot answer their questions:
`materials.py` holds the texture and alpha clip state the material editor edits,
and `camera.py` holds the orbit state the viewport needs. Both are pure numpy
and pure python so they are testable without a window and reusable from the CLI.

## 3. Load path

    AtreeResource.load(path)
      -> container.read_container      header parse, validate, lz4 decode
      -> container.array_views         eleven zero copy numpy views
      -> container.split_material_names
      -> model.HierarchyIndex          one vectorized pass over nodes and representations

Measured on the shipped assets, best of 10: 0.007 s for the D file (8179312 bytes of
payload) and 0.054 s for the A file (71976932 bytes). Nothing copies element data
during load, so the cost is one decompression plus a few million numpy operations.

## 4. Decode path

    AtreeResource.geometry(representation_index)
      -> the representation row's type decides mesh or voxel (0 mesh, 1 voxel)
      -> positions and indices sliced from mesh_positions / mesh_indices
      -> container.attribute_dtype builds the strided record view of the
         attribute stream, decode.decode_attributes splits it into channels
      -> brick fields expand to voxel centers and per voxel brick index
      -> result is cached per representation

Mesh vertices and voxels read the one attribute stream: a row's `attribute_offset`
and `attribute_stride` locate its records, and a brick's `vertex_offset` counts from
the first voxel of the row that owns it, so `attribute_offset + vertex_offset *
attribute_stride` is the byte address. The record is fixed: 4 bytes of octahedral
normal (2 payload bytes and 2 zero pad), 4 bytes of tangent only when the header sets
`has_tangents`, 4 bytes of RGBA8 colour always, then `num_tex_coords` pairs of `u16` --
so `4 + (4 if has_tangents) + 4 + 4 * num_tex_coords`. `has_vertex_colors` says whether
those colour bytes carry data or the white written for inputs without colours; it never
removes the field. That single stream is why the ladder a leaf
carries and the proxy an internal node carries decode through the same call. On the
shipped assets the shape of the tables is fixed: an internal node carries exactly one
voxel representation, a leaf carries the part's whole ladder of four to seven, the two
sets never overlap, and a mesh representation belongs to one distinct part that many
leaves share -- asset A has 7 mesh rows referenced by 1181 leaf slots and 1224 voxel
rows. Two more reads the layering depends on: `instance_index` is not the node index,
and the header's `mesh_bounds_min` / `mesh_bounds_max` equal the root node's bounds while
its `mesh_sphere` does not equal the root node's `lod_sphere`.

Decoding is lazy per representation, which is what the interactive viewer needs:
selecting a node costs one representation, not the file. The cache returns the same
object for repeated calls, so `render.GeometryCache` can key its GPU buffers by
identity. Measured: 0.066 s to decode all 164 voxel representations of D (124979
voxels), 0.145 s for all 7 mesh representations of A (1916371 triangles), 0.53 s for
A's 1224 voxel representations (1018516 voxels).

The payload stays alive inside the resource, so a `Geometry` outlives nothing it
depends on; but its `positions` and `indices` are copies, so a caller may keep
them after the resource is dropped.

## 5. The space invariant

`Geometry.space` and the resource's space lookup encode the single most
important rule in the viewer, described in `docs/FORMAT.md` section 6: local
space for a leaf's mesh and the voxel levels of the instance it belongs to,
assembly space for an internal node's proxy voxels.
`transformed_positions(node, representation_index)` applies it, and the renderer draws
exactly those positions with the identity model matrix, or uploads
`node_transform(node)` only for local space rows. Getting this wrong renders
each proxy once per instance of the group it summarizes.

The two spellings are the rule, so they are pinned rather than defaulted:
the values are `"local"` and `"assembly"` and anything else raises
(`docs/CONTRACT.md` 10.86). That is the code now: `render/geometry.py:91-93` is the lane
table and `normalize_draw_space` (`:842-858`) refuses a token outside it with
`draw space %r is not one of %s, so it has no lane 21 value and no transform rule`,
while `core/resource.py:representation_space` asks the node table for the
owner's space; `model.py:space_name` (`:631`) is the sibling that refuses, and it already
declines to guess a space name for that reason, so a misspelled space can no
longer place vertices by one rule and report them by the other.

## 6. Error model

Three types, all single line ASCII: `AtreeError` as the base,
`AtreeFormatError` for a file or argument that cannot be understood, and
`AtreeIoError` for a path that cannot be read. Every layer that *reads the
file* raises into this vocabulary, so the CLI envelope's `err` field can
carry `str(exc)` verbatim without a newline breaking the JSON line protocol.

The upload path is the exception, and it is documented here rather than
discovered in a failure: `render/geometry.py:GeometryUploadError` defines
`GeometryUploadError(RuntimeError)`, raised for a record it cannot pack, and it is not
an `AtreeError`, which is why the envelope still prints it, because the rule that
matters for the protocol is single line ASCII, not the class name -- 10.86's
space refusal is deliberately raised as that existing upload error rather
than as a new core type, so a bad space string reads like every other
refused upload.

## 7. Dependency bootstrap

`atreeviewer/_deps.py` resolves two things the repository does not put on the
path for us: the gitignored `assets/` directory and the lz4 wheel that lives in
the repository root's `cache/pydeps`. `_deps.ensure_lz4()` splices candidate
directories into `sys.path` and imports the module lazily, which is the only
place lz4 is imported anywhere. `container.py` calls it from inside
`decompress_payload`, so importing `atreeviewer.core` succeeds even where lz4 is
missing; the failure surfaces only when a compressed file is opened. Nothing
outside `_deps.py` may hardcode an absolute asset or dependency path.

The asset scan is deliberately one directory deep: `find_assets` globs
`ASSET_GLOB = "*.atree"` inside `assets/yoshino_cherry_01`
(`resource.py:ASSET_GLOB`, `find_assets`), so the four shipped files at the top of that
directory -- `Tree_Yoshino_Cherry_01_A` through `_D`, all carrying container version 2
and format version 5 -- are the whole set a test, a harness call or a pixel baseline can
reach. No suite, harness entry or baseline walks a subdirectory of the asset folder.

## 8. Test strategy

`tests/test_core_format.py` is unittest based and runnable without pytest, in
under seven seconds. It covers four things that unit tests of pure functions
cannot: the real header offsets against the documented table, the structural
invariants of the shipped assets, the numeric sanity of decoded channels, and
the failure paths of a corrupted file. The brick bit layout is additionally
pinned by a hand written copy of the C++ `packBrick` shifts, so a decoder that
drifts from the builder is caught even when every asset happens to agree.

`tests/test_static_rules.py` is where a rule that no data can violate still
gets paid for: it reads the requirement matrix out of
`test_cli_end_to_end.py` and the published table out of `README.md`, pins
each CLI-visible universe to the module that owns it, and is the home of the
source-shaped checks -- including the ban on selecting a representation by
position that `docs/CONTRACT.md` 10.81 asks for. Synthetic fixtures are
cached under `cache/selftest/synth`, and a cached file is reused whether or
not the writer agrees with it (`harness.py:synthetic_assets` `:179`). So after a
format change, `--refresh` is a correctness step and not a speed one: a
fixture older than its writer looks exactly like a reader regression.
