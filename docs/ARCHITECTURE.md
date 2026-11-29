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

`container.py` knows the file: the 240 byte header dtype, the twelve element
sizes, the array table, lz4 framing, the strided attribute dtypes. It validates
the header and hands back numpy views. It never interprets a bitfield.

`decode.py` knows the math: bit reversed brick masks, the 19 bit signed origin,
octahedral normals and tangents, UV dequantization, RGBA normalization, voxel
centers, material range expansion. Every function takes and returns numpy
arrays; none iterates in Python. It has no knowledge of files or of the
hierarchy, which is what makes it testable against hand computed bit patterns.

`model.py` knows the tree: which node is a leaf, which clusters a node owns,
which space a cluster lives in, which representation list a node offers, and the
`Geometry` and `RepresentationId` types everything else passes around.

`resource.py` is the facade. It loads, keeps the payload buffer alive so the
views stay valid, builds the `HierarchyIndex` once, and caches one decoded
`Geometry` per cluster.

Two helpers exist because the file format cannot answer their questions:
`materials.py` holds the texture and alpha clip state the material editor edits,
and `camera.py` holds the orbit state the viewport needs. Both are pure numpy
and pure python so they are testable without a window and reusable from the CLI.

## 3. Load path

    AtreeResource.load(path)
      -> container.read_container      header parse, validate, lz4 decode
      -> container.array_views         twelve zero copy numpy views
      -> container.split_material_names
      -> model.HierarchyIndex          one vectorized pass over nodes and clusters

Measured on the shipped assets: 0.011 s for the D file (8.7 MB payload) and
0.07 s for the A file. Nothing copies element data during load, so the cost is
one decompression plus a few million numpy operations.

## 4. Decode path

    AtreeResource.geometry(cluster)
      -> flags decide mesh or voxel
      -> positions and indices sliced from mesh_positions / mesh_indices
      -> container.attribute_dtype builds the strided record view of the
         attribute stream, decode.decode_attributes splits it into channels
      -> brick fields expand to voxel centers and per voxel brick index
      -> result is cached per cluster

Decoding is lazy per cluster, which is what the interactive viewer needs:
selecting a node costs one cluster, not the file. The cache returns the same
object for repeated calls, so `render.GeometryCache` can key its GPU buffers by
identity. Measured: 0.066 s to decode all 164 voxel clusters of D (198670
voxels), 0.145 s for all 7 mesh clusters of A (1.9 M triangles), 0.53 s for
A's 1230 voxel clusters (1.57 M voxels).

The payload stays alive inside the resource, so a `Geometry` outlives nothing it
depends on; but its `positions` and `indices` are copies, so a caller may keep
them after the resource is dropped.

## 5. The space invariant

`Geometry.space` and `AtreeResource.cluster_space` encode the single most
important rule in the viewer, described in `docs/FORMAT.md` section 6: part space
for a leaf's mesh and its part's voxel levels, assembly space for an internal
node's proxy voxels. `transformed_positions(node, cluster)` applies it, and the
renderer should draw exactly those positions with the identity model matrix, or
upload `node_transform(node)` only for part space clusters. Getting this wrong
renders each proxy cluster once per instance of the group it summarizes.

## 6. Error model

Three types, all single line ASCII: `AtreeError` as the base,
`AtreeFormatError` for a file or argument that cannot be understood, and
`AtreeIoError` for a path that cannot be read. Every layer raises into this
vocabulary, so the CLI envelope's `err` field can carry `str(exc)` verbatim
without a newline breaking the JSON line protocol.

## 7. Dependency bootstrap

`atreeviewer/_deps.py` resolves two things the repository does not put on the
path for us: the gitignored `assets/` directory and the lz4 wheel that lives in
the repository root's `cache/pydeps`. `_deps.ensure_lz4()` splices candidate
directories into `sys.path` and imports the module lazily, which is the only
place lz4 is imported anywhere. `container.py` calls it from inside
`decompress_payload`, so importing `atreeviewer.core` succeeds even where lz4 is
missing; the failure surfaces only when a compressed file is opened. Nothing
outside `_deps.py` may hardcode an absolute asset or dependency path.

## 8. Test strategy

`tests/test_core_format.py` is unittest based and runnable without pytest, in
under seven seconds. It covers four things that unit tests of pure functions
cannot: the real header offsets against the documented table, the structural
invariants of the shipped assets, the numeric sanity of decoded channels, and
the failure paths of a corrupted file. The brick bit layout is additionally
pinned by a hand written copy of the C++ `packBrick` shifts, so a decoder that
drifts from the builder is caught even when every asset happens to agree.
