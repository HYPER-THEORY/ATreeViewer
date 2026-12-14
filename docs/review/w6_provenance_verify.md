# W6 provenance verification: the two refusal tables and the facade paragraph

Closed on `dev/3-w7`. Two allowlist rows deferred a promise back to dev3:

    W-HISTORY-CORE   0   dev3   next merge: dev3 verifies the two refusal-table comments
    W-HISTORY-UI     0   dev3   next merge: dev3 re-reads the facade provenance paragraph

Every claim below was re-read against the encoding authority, the shipped bytes, or a
commit object -- not against the comment that makes it and not against memory. Where a
claim did not survive, the comment is corrected in this branch and the verdict says so.

## 0. The authority, and one correction to the dispatch

The dispatch named `C:/Users/hyper/Desktop/Projects/GitHub/ARP/Source/AssemblyTree/Builder/`.
That path does not exist. The tree that is on this machine, and the one the repo has
always cited, is:

    C:/Users/hyper/Desktop/Github/ARP/Source/AssemblyTree/Builder/

Both cited headers are there:

    245 AssemblyTreeResources.h
     87 AssemblyTreeDefinitions.h

Nothing in the claims depends on the difference, but the record states it because the
dispatch's path cannot be re-run by the next reader.

Lines used as authority, quoted verbatim:

| file:line | text that matters |
| --- | --- |
| Resources.h:31-37 | `struct PackedInstance { float transform[3][4]; float maxScale; };` then `static_assert(sizeof(PackedInstance) == 52, ...)` |
| Resources.h:57 | `float lodError; ///< Error of the node's coarsest representation.` |
| Resources.h:63 | `uint32_t meshClusterIndex; ///< Leaf only, else InvalidIndex.` |
| Resources.h:64-65 | `voxelIndexOffset` / `voxelIndexCount; ///< Number of voxel clusters, ordered fine to coarse: LOD0 is the finest.` |
| Resources.h:76-78 | "A voxel cluster's LOD error is its voxel size ... A part's voxel levels are in part space, the BVH's proxies in assembly space." |
| Resources.h:162-164 | "clusters part by part, each part's mesh then its voxel levels fine to coarse, then the voxel levels of the BVH's nodes in node order" |
| Resources.h:202-203 | `std::vector<uint32_t> voxelClusterIndices;` / `std::vector<PackedCluster> clusters;` |
| Resources.h:103 | `static_assert(sizeof(PackedCluster) == 64, ...)` |
| Resources.cpp:41-55 | `enum ArrayIndex : uint32_t { kArrayMaterialNames, kArrayInstances, kArrayNodes, kArrayVoxelClusterIndices, kArrayClusters, ... kArrayCount };` |
| Resources.cpp:59-71 | `constexpr size_t kElementSizes[kArrayCount] = { 1, sizeof(PackedInstance), sizeof(PackedNode), sizeof(uint32_t), sizeof(PackedCluster), ... };` |
| Resources.cpp:108 | `static_assert(sizeof(FileHeader) == 168, "FileHeader layout changed.");` |
| Definitions.h:78 | `constexpr uint32_t FormatVersion = 4;` |
| Definitions.h:80-82 | `InvalidIndex` = absent index: "a leaf's children, an internal node's instance and mesh cluster" |

The ruling in force is written in the authority, not in the viewer: `voxelIndexCount` is
"ordered fine to coarse: LOD0 is the finest" (Resources.h:65).

## 1. atreeviewer/cli/protocol.py -- the RETIRED_WIRE_KEYS comment (:161-199)

Table declaration: `atreeviewer/cli/protocol.py:200`, 14 entries (`part`, `parts`,
`builder_version` carry `None`). The allowlist row cites `protocol.py:194`; that anchor
is stale by six lines and lands in prose, not in the table (see section 5).

Method. A retired name counts as a *key* only on one of two syntaxes, so prose cannot
inflate a number: `"name":` (a dict entry the writer defined) and `["name"]` (a subscript
the writer read or wrote).

    $ py tools/_rename.py --gate | head -1        # the tree the claims are made against
    (branch dev/3-w7 at e11385d + this round's comment commits)

Key-syntax census at `4d19774` (the commit the comment names as its source):

    name                  controller. resource.py _fallback.p protocol.py total
    cluster             6+8         2+0         3+0         0+0           19
    clusters            1+1         1+1         2+0         0+0            6
    voxel_clusters      2+1         2+0         1+0         0+0            6
    mesh_clusters       1+1         1+0         1+0         0+0            4
    voxel_cluster_indices0+0         0+1         0+0         0+0            1
    mesh_cluster        1+0         1+0         0+0         0+0            2
    cluster_count       0+0         0+0         0+0         0+0            0  <-- never a key in these files
    cluster_summary     1+0         0+0         0+0         0+0            1
    published_cluster   1+0         0+0         0+0         0+0            1
    voxel_cluster       0+0         0+0         0+0         0+0            0  <-- never a key in these files
    cluster_bounds      0+0         0+0         0+0         0+0            0  <-- never a key in these files
    part                2+0         1+0         0+0         0+0            3
    parts               0+1         1+0         0+0         0+0            2
    builder_version     0+0         1+0         0+0         0+0            1

Whole-tree witness list at the same commit, same syntax, for the three names that look
weakest, plus the accessor:

    == cluster_count ==            (0 key witnesses anywhere)
       _fallback.py:958  def cluster_count(self) -> int:
       model.py:270       "cluster_count",                 # __slots__, not a key
       model.py:286       self.cluster_count = int(clusters.shape[0])
       resource.py:780    "clusters": self.cluster_count(),   # the value went out under other keys
       resource.py:782    "mesh_clusters": self.cluster_count() - int(np.count_nonzero(voxel_mask)),
    == cluster_bounds ==
       protocol.py:78     DEBUG_LAYERS = ("bvh_box", "lod_sphere", "cluster_bounds", ...)   # a token, not a key
       render/debug_overlay.py:79  "cluster_bounds": (1.00, 0.40, 0.80, 1.0),                        # a palette key
    == voxel_cluster ==
       render/channels.py:627  "voxel_cluster": bool(voxel) if voxel is not None else None,     # a reply key
    == node_mesh_cluster ==
       resource.py:299      def node_mesh_cluster(self, node):
       _fallback.py:1004    def node_mesh_cluster(self, node: int) -> Optional[int]:
       controller.py:980    mesh = resource.node_mesh_cluster(int(node)) if hasattr(...) else _row_int(row, "mesh_cluster_index")

Replay of a real pre-rename session through the current door. The old build was taken out
of the repo object store without touching any branch:

    $ git archive c04c55f | tar -x -C "$TEMP/s6_old"      # c04c55f == bf5df80^
    $ cd "$TEMP/s6_old" && py -X utf8 -m atreeviewer --cli --json-stdio --stub-renderer \
        --load <asset> --commands "status; info; representations 0; representations 5; nodes 0;
        node 5; lod 5; hierarchy; stats; shapes; channels 0; materials; overlay; bounds 0;
        mesh 0; depth 0; source 0; parts; instances; search box; camera; version; debug"

`c04c55f` is `bf5df80^` as the comment says:

    $ git log --oneline -1 bf5df80^
    c04c55f fix(tests): the projection cache gate prices the reads it means to, ...

Five sessions: the four archived format 3 assets under
`assets/yoshino_cherry_01/2026.6.5/` (`A B C D`) and that build's own synthetic fixture --
`ensure_default_asset` in that build's `tests/fixtures/synth_assets.py`, which writes a
5-node `tiny_tree.atree` (8016 bytes) -- loaded the same way. Each line was decoded by the
merged tree's `atreeviewer.cli.protocol.strict_loads`, then compared against the payload's
own key set. The first pass sent the *current* grammar's command names, so the old build
answered 18 of its 25 lines per session with `unknown command`; that capture measures the
probe rather than the door, and it is kept here because the difference is the lesson:

    pass 1: A B C D SYN  lines=25 refused=6 each
            UNION lines=125 refused=30 distinct-table-keys=8
            unwitnessed -> cluster_count cluster_summary mesh_cluster part published_cluster voxel_cluster

The second pass sent the old build's own served commands --

    ping; info; describe; describe 5; describe 5 0; nodes 200; node drawn; representations 5;
    select 5; pick 5 0; channel; vertex_color raw; voxel_backend hardware;
    voxel_granularity voxel; debug all on; debug mip_label off; camera fit; stats; tab list;
    layout tabs; material list; help

which is what its own `help` reply lists -- and the door then sees what the wire carried:

    A   lines=23 ok=true=22 refused=11 keys=builder_version cluster cluster_bounds cluster_summary clusters mesh_cluster mesh_clusters part parts published_cluster voxel_cluster voxel_cluster_indices voxel_clusters
    B   lines=23 ok=true=22 refused=11 keys=builder_version cluster cluster_bounds cluster_summary clusters mesh_cluster mesh_clusters part parts published_cluster voxel_cluster voxel_cluster_indices voxel_clusters
    C   lines=23 ok=true=22 refused=11 keys=(identical to A)
    D   lines=23 ok=true=22 refused=11 keys=(identical to A)
    SYN lines=23 ok=true=17 refused= 7 keys=builder_version cluster cluster_bounds clusters mesh_cluster mesh_clusters part parts voxel_cluster voxel_cluster_indices voxel_clusters
    TOTAL lines=115 served=105 refused=51 distinct-table-keys=13
    unwitnessed -> cluster_count
    accepted although carrying a table key: 0
    refused although carrying none: 0
    table size: 14

`SYN` answers six lines with errors because that fixture has 5 nodes, so every `node 5`
command is out of range; `debug all on` is the one error the real assets share
(`StubRenderer has no set_debug`). The per-session key set is identical across the four
archived assets because the same commands run on each; refusal stops at the first retired
key a line carries, so a line is counted once, while the key set is read off the decoded
payload.

Which reply carried which key, first occurrence, tier A of the second pass:

    builder_version       -> cmd info           | cluster_bounds    -> cmd describe
    clusters              -> cmd load           | cluster_summary   -> cmd describe
    mesh_clusters         -> cmd load           | mesh_cluster      -> cmd describe
    voxel_clusters        -> cmd load           | part              -> cmd describe
    cluster               -> cmd describe       | published_cluster -> cmd describe
    voxel_cluster_indices -> cmd info           | voxel_cluster     -> cmd channel
    parts                 -> cmd info           | cluster_count     -> NEVER SEEN

### Verdicts for protocol.py

| # | anchor | quoted text | authority / evidence | verdict |
| --- | --- | --- | --- | --- |
| P1 | :162-163 | "what this table refuses are the fourteen names that were reply keys at ``4d19774``" | thirteen were, by two independent bases: the key-syntax census gives a witness in the writer files for 11 (`cluster_count`, `voxel_cluster`, `cluster_bounds` have none there), and the whole tree at that commit carries `voxel_cluster` as a row key (`atreeviewer/render/channels.py:627`, `"voxel_cluster": bool(voxel) ...`) and `cluster_bounds` as a debug-layer name the session echoed on the wire (`atreeviewer/render/channels.py:647` `DEBUG_LAYER_NAMES`, `atreeviewer/render/debug_overlay.py:79` palette), both of which the replay then saw as reply keys: `data.state.debug_layers.cluster_bounds`. `cluster_count` is the one name that was never a key anywhere and never reached the door | **CORRECTED** (by one name) |
| P2 | :163-165 | "the commit's ``protocol.py`` carries none of them as a key, so the side this door refuses never wrote them" | census column `protocol.py` = 0+0 for all 14; the only old word in that file at that commit is `cluster_bounds` as a `DEBUG_LAYERS` tuple member (:78), which is a grammar token and is refused today by `RETIRED_COMMAND_WORDS:281` | **HELD** |
| P3 | :165-166 | "``tools/_apply_naming.py`` applied 8 of the 14 as ``KEYS``" | `tools/_apply_naming.py:153-162` lists exactly `cluster`, `clusters`, `part`, `parts`, `mesh_cluster`, `voxel_cluster`, `voxel_clusters`, `mesh_clusters` = 8, all present in the table | **HELD** |
| P4 | :167-170 | "this table also refuses the six the rewriter left alone -- ``builder_version``, ``cluster_bounds`` and ``cluster_count`` are refused as reply keys, as are ``cluster_summary``, ``published_cluster`` and ``voxel_cluster_indices``" | the set is exactly table minus `KEYS` = those six; the clause "are refused as reply keys" is true of five of them (`builder_version` from `info`, `cluster_bounds` as `data.state.debug_layers.cluster_bounds` on the `describe` reply, `cluster_summary` and `published_cluster` from `describe`, `voxel_cluster_indices` from `info` -- all five witnessed on the replay), and false of `cluster_count` | **CORRECTED** (one clause) |
| P5 | :171-173 | "it wrote ``cluster`` 19 times, ``part`` 9 and ``voxel_cluster`` 8 in ``atreeviewer/cli/controller.py``" | controller.py alone, key syntax: `cluster` 6+8=14, `part` 2+0=2, `voxel_cluster` 0. The three figures are three different bases: 19 is the *three-file* key total for `cluster` (14+2+3); 8 is the number of *lines* in controller.py containing the substring `voxel_cluster`, all of them `voxel_clusters` or `voxel_cluster_indices` and none a bare key; no basis reproduced for 9 (`part` is 2 keys there, 3 across the writer files, 8 tree-wide). The sentence attributes to one file what two of its numbers measured across three | **CORRECTED** |
| P6 | :174-178 | "A ``None`` value is a key the rename deleted rather than moved: ... no column in a format 4 container (B07, B14) or no field in the fixed header (B15), whose size and per field offsets are dev6's single source (``HEADER_SIZE`` and the derived ``HEADER_FIELD_OFFSETS``, cross-checked against ``DOCUMENTED_OFFSETS`` at import)" | `container.py:34` `HEADER_SIZE = 168`, `:114` `assert HEADER_DTYPE.itemsize == HEADER_SIZE`, `:122` `HEADER_FIELD_OFFSETS = _field_offsets()`, `:126-160` `DOCUMENTED_OFFSETS` + the two import-time asserts. `HEADER_DTYPE` (`:88-112`) has no `builder_version` field; `ARRAY_ELEMENT_SIZES` (`:84`) has
`52` at the instances position, which matches `static_assert(sizeof(PackedInstance) == 52)`
(Resources.h:37), whose two members are the matrix and the scale only -- no part column | **HELD** |
| P7 | :182-185 | "Thirteen of the fourteen have been seen on a real reply stream: ... refused 10 of 24 replies and named 13 distinct retired keys, with no line that carries a retired key accepted and no clean line refused" | the coverage half is exactly right: the grammar-matched replay refused 51 of 115 served lines and named **13** distinct table keys, with `cluster_count` the sole name it never saw. The perfect-match half is exactly true: 0 accepted-with-key, 0 refused-without-key. Only the volume figure is off -- 10 of 24 is a smaller capture than the same door answers today, and the ratio that matters (every retired-key line refused) is the claim the numbers support | **HELD** (coverage and property) / **CORRECTED** (10 of 24 -> 51 of 115) |
| P8 | :186-188 | "``cluster_count`` is the exception, and this table refuses it defensively rather than measurably: at ``4d19774`` ``atreeviewer/core/resource.py`` and the fallback reader wrote it" | the exception half is right and is now the only wrong-name in the table: `cluster_count` is the sole key neither census nor replay ever witnessed. But they did not write it *as a key*: `resource.py:271 def cluster_count`, `_fallback.py:958 def cluster_count`, `model.py:270` `__slots__`. The number they computed went out under `clusters` and `mesh_clusters` (`resource.py:780,782`). The defensive refusal is still right, for a different reason | **CORRECTED** |
| P9 | :191-193 | "It refuses neither ``part_index`` nor ``mesh_cluster_index``: those are dtype field reads inside the controller (3 hits at ``4d19774``)" | exactly 3: `controller.py:871` `instances["part_index"]`, `:989` `instances["part_index"]`, `:980` `_row_int(row, "mesh_cluster_index")`. The authority agrees they are columns, not wire keys: `partIndex` exists only builder-side (`ATreeBuilder.h:38`, `AssemblyTree.cpp:34`), and `meshClusterIndex` is a `PackedNode` field (Resources.h:63) | **HELD** |
| P10 | :193-194 | "it refuses ``node_mesh_cluster`` because the resource exposed that one as an accessor rather than as a key the wire carried" | `resource.py:299` and `_fallback.py:1004` both `def node_mesh_cluster`; the 0 key witnesses above confirm it never crossed as a key | **HELD** |
| P11 | :196-199 | "this table refuses neither ``rep_cluster``, ``clusters_own`` nor ``chosen_cluster``, and it refuses no ``cluster_space`` here ... ``atreeviewer.ui.facade`` is the door that refuses those four names" | none of the four is in `RETIRED_WIRE_KEYS` (:200-214); all four are in `facade.RETIRED_ROW_KEYS` (section 3) | **HELD** |

## 2. atreeviewer/core/container.py -- the ARRAY_NAMES provenance comment (:55-59)

Quoted, as merged:

    :55  #: Payload section names, in ``kArrayIndex`` order. The builder still calls the two
    :56  #: representation sections ``voxel_representation_indices`` and ``representations``; the viewer
    :57  #: vocabulary retired that noun (docs/NAMING.md A01/A02), and a section name here is a
    :58  #: viewer name, not a transcription of the C++ symbol: the payload is located by
    :59  #: position, so the rename moves no byte and both spellings read the same file.

The builder's own names, from the authority the sentence speaks about:

    Resources.cpp:41  enum ArrayIndex : uint32_t
    Resources.cpp:45      kArrayVoxelClusterIndices, ///< uint32_t.
    Resources.cpp:46      kArrayClusters,            ///< PackedCluster.
    Resources.h:202       std::vector<uint32_t> voxelClusterIndices;
    Resources.h:203       std::vector<PackedCluster> clusters;

And docs/NAMING.md, which the same sentence cites two rows from:

    | A01 | ARRAY_NAMES[4] == "clusters"        | "representations" (Q2, not a proposal any more) |
    | A02 | ARRAY_NAMES[3] == "voxel_cluster_indices" | "voxel_representation_indices" (Q2) |

### Verdicts for container.py

| # | anchor | quoted text | evidence | verdict |
| --- | --- | --- | --- | --- |
| C1 | :55 | "in ``kArrayIndex`` order" | no such symbol. The enum type is `ArrayIndex` (Resources.cpp:41) and its members are `kArray*` | **CORRECTED** |
| C2 | :55-56 | "The builder still calls the two representation sections ``voxel_representation_indices`` and ``representations``" | the builder calls them `kArrayVoxelClusterIndices` / `kArrayClusters` and stores them as `voxelClusterIndices` / `clusters`; the two names in the sentence are the *viewer* spellings, which is what the rest of the same sentence says they are not. NAMING A01/A02 record the direction: `"clusters"` -> `"representations"` | **CORRECTED** (subject and object swapped) |
| C3 | :55-59 order claim | the 12 `ARRAY_NAMES` entries (`:60-72`) sit in the enum's order | positional match, entry by entry: material_names/kArrayMaterialNames, instances, nodes, voxel_representation_indices/kArrayVoxelClusterIndices, representations/kArrayClusters, material_ranges, decode_infos, mesh_positions, mesh_indices, mesh_attributes, bricks, voxel_attributes | **HELD** |
| C4 | :59 | "the payload is located by position, so the rename moves no byte and both spellings read the same file" | Resources.cpp:257-260 sums `header.counts[i] * kElementSizes[i]` over the enum indices and Resources.cpp:330-337 re-checks it on read -- offsets come from the counts, and no section name is ever read from the file | **HELD** |
| C5 | :79-80 | "``kElementSizes`` in AssemblyTreeResources.cpp" | the symbol is there, Resources.cpp:59 | **HELD** |
| C6 | :84 | `ARRAY_ELEMENT_SIZES = (1, 52, 76, 4, 64, 12, 64, 12, 4, 1, 20, 1)` | one-to-one with Resources.cpp:59-71 under the format's own asserts -- `sizeof(PackedInstance)` 52 (Resources.h:37), `sizeof(PackedNode)` 76 (:67), `uint32_t` 4, `sizeof(PackedCluster)` 64 (:103), `sizeof(PackedMaterialRange)` 12 (:112), `sizeof(PackedDecodeInfo)` 64 (:121), `sizeof(float3)` 12 (Resources.cpp:57), 4, 1, `sizeof(PackedBrick)` 20 (Resources.h:138), 1. And on the shipped bytes: `sum(count * size) == header.payload_size` for all four files | **HELD** |
| C7 | :84-85 | "Format 4 shrank the instance record from 56 to 52 bytes by dropping its ``part_index`` column" | v3 reader at `3e7734b`: `ARRAY_ELEMENT_SIZES = (1, 56, ...)` and `INSTANCE_DTYPE` names `('part_index', 'transform', 'max_scale')`; v4 authority has two members and `static_assert(... == 52)`. Re-measured on the archived format 3 tier D file with that old reader: `HEADER_SIZE 240`, `payload_size 8729392 == sum(count*size) 8729392`, `instances dtype names ('part_index','transform','max_scale') itemsize 56` | **HELD** |
| C8 | :8-9 (module docstring) | "the header shrank from 240 to 168 bytes and ``PackedInstance`` lost its ``part_index`` field" | same measurement: `3e7734b` `HEADER_SIZE = 240` vs `container.py:34` `HEADER_SIZE = 168`; Resources.cpp:108 `static_assert(sizeof(FileHeader) == 168, ...)` | **HELD** |
| C9 | :87-88 | "the C++ FileHeader has no padding either, and the static_assert in the builder pins it to 168 bytes" | Resources.cpp:108, quoted above | **HELD** |
| C10 | :1094-1097 | "``meshClusterIndex`` of ``PackedNode`` (``AssemblyTreeResources.h:63``), whose own condition is 'Leaf only, else InvalidIndex'" | Resources.h:63 is exactly that field with exactly that comment; Definitions.h:80-82 names the same condition. This is the site `--gate` called an unsubstantiated origin claim last round; it now cites a line that says what is quoted | **HELD** |
| C11 | :1174 | "Format 3 stored ``part_index`` first; the v4 instance record starts at the matrix" + `assert tuple(INSTANCE_DTYPE.names) == ("transform", "max_scale")` | v3 names above put `part_index` at offset 0 of the record; the assert runs at import | **HELD** |
| C12 | :1177-1179 | "the 240 byte layout had a trailing pad word, the 168 byte one does not" + `assert HEADER_FIELD_OFFSETS["counts"] + 4 * MAX_ARRAYS == HEADER_SIZE` | 168 = offsets + 12 counts with no tail, checked at import; the v3 dtype at `3e7734b` ends its documented offsets one word after the counts | **HELD** |
| C13 | :19-21 | "It is stated here rather than only in the layer above so this reader and ``atreeviewer.cli._fallback`` refuse the same file for the same reason at the same point" | one identical ASCII sentence in both readers, found at `container.py:766` (stage 4 of `validate_tree`, `:610`) and `_fallback.py:1108` (in `_check_voxel_spans`, `:1062`), both on the load path | **HELD** |

## 3. atreeviewer/ui/facade.py -- the A42 block, the tie figure, the provenance paragraph

    $ py -X utf8 "$TEMP/s6_bytes.py"
    A nodes=2361  reps=1236  vci=8888  multi=1181  descending=0 coarse-ties=94 fine-ties=0
      voxel levels per leaf: [(5, 251), (6, 509), (7, 63), (8, 264), (9, 94)]   per internal: [(1, 1180)]
    B nodes=1573  reps=842   vci=5656  multi=787   descending=0 coarse-ties=1  fine-ties=0
      voxel levels per leaf: [(5, 200), (6, 413), (7, 1), (8, 172), (9, 1)]     per internal: [(1, 786)]
    C nodes=1235  reps=637   vci=4039  multi=618   descending=0 coarse-ties=0  fine-ties=0
      voxel levels per leaf: [(5, 286), (6, 332)]                              per internal: [(1, 617)]
    D nodes=291   reps=165   vci=920   multi=146   descending=0 coarse-ties=0  fine-ties=0
      voxel levels per leaf: [(5, 101), (6, 45)]                               per internal: [(1, 145)]
    FLEET nodes=5460 multi-level=2732 descending=0 coarse-ties=95 fine-ties=0 vci=19503

    A size=56686507 sha=20311c3d8aa7   B size=54330066 sha=71ad639df4ec
    C size=10462304 sha=06fea5620e63   D size=6567570  sha=80568f377664
    A payload_size=75679092 == sum(count*size)=75679092 (and for B, C, D alike)

The probe uses nothing but `atreeviewer.core.container`: it reads `voxel_index_offset` and
`voxel_index_count` off the node rows and `lod_error` off the representation rows they index,
so the numbers are the file's, not a layer's summary of the file.

### Verdicts for facade.py

| # | anchor | quoted text | evidence | verdict |
| --- | --- | --- | --- | --- |
| F1 | :979-981 | "the shipped coarse ends really do tie -- 94 of tier A's 1181 multi level nodes share one largest ``lod_error``, and 95 of the 2732 multi level spans of the four shipped files do (A 94, B 1, C 0, D 0)" | measured off the bytes above: A multi 1181 / coarse-ties 94, B 787 / 1, C 618 / 0, D 146 / 0, fleet 2732 / 95; and `nodes 2361 / reps 1236 / vci 8888` match the delivered figures | **HELD** |
| F2 | :982-984 | "Re-measured 2026-12-14 by ``tools/_order_scan.py`` on the shipped bake, which is the table ``docs/order_impact.md`` section 0 prints now" | `docs/order_impact.md:30-35` prints A 2361 1236 8888 1181 1087 0 94, B 787 1, C 618 0, D 146 0, and `py tools/_order_scan.py` on the four shipped files printed the same figures this session. The table's own date line (:28) still reads 2026-12-13; the numbers are what it prints now | **HELD** |
| F3 | :904-905 | "All 2732 multi level ladders measured across the four shipped assets are non-decreasing in ``lod_error``" | descending=0 in all four files, on 2732 multi-level spans | **HELD** |
| F4 | :906 | "(proposed ruling 10.82)" | 10.82 is not proposed: `docs/CONTRACT.md:6635` "## 10.82 A node span whose lod_error decreases is refused; a tie is not", "**The message, landed.**", with both readers' anchors | **CORRECTED** |
| F5 | :2517-2518 | "Fine to coarse, which is the order format 4 stores, so LOD 0 is the finest proxy" | Resources.h:65 "ordered fine to coarse: LOD0 is the finest"; Resources.h:162-163 states the same for the cluster order; the measured ladders never decrease | **HELD** |
| F6 | :2518-2519 | "and the error rises with the ladder position" | non-decreasing, not strictly rising: 95 of the 2732 spans repeat the coarse-end value, and Resources.h:76 makes `lod_error` the voxel size, which two levels can share | **CORRECTED** (one word) |
| F7 | :2519-2521 | "which is the wave 2 ruling on ``docs/NAMING.md`` Q9 (that file is still a proposal, so this comment is the applied record)" | `docs/NAMING.md:3` "Status: **adjudicated and binding.**", and Q9 at :34 is the rule the sentence describes. The parenthetical is false | **CORRECTED** |
| F8 | :2521-2523 | "The counter below is named ``lod_index`` for the reason NAMING A42 gives: it is a position in this node's ladder, which is what the published key holds" | A42 (`docs/NAMING.md:271`) states a scope, not that reason: "the `rank` parameter of `voxel_label` becomes `lod_index` (Q9) -- **landed** at `model.py:voxel_label`". The reason is Q9's | **CORRECTED** (attribution) |
| F9 | :2523-2525 | "It is still derived independently of this counter -- ``fill_lod_indices`` reads the error, not the loop" | `facade.py:921-948`: mesh rows are skipped, a stated ``lod_index`` outranks a derived one, the sort key is `float(row["lod_error"])`, and the published slot comes from `enumerate(voxels)` after that sort | **HELD** |
| F10 | :2528-2530 | "no shipped asset does (every internal node of all four files carries exactly one)" | internal-node histograms above: every internal node in A/B/C/D has `voxel_index_count == 1` (1180, 786, 617, 145 of them), while leaves carry 5 to 9 | **HELD** |
| F11 | :650-653 | "this table refuses every name in it: eight of the nine are string literals in the pre-rename facade (``git show 4d19774:atreeviewer/ui/facade.py``)" | `RETIRED_ROW_KEYS` (`:678-688`) has exactly 9 entries. Literal census in `git show 4d19774:atreeviewer/ui/facade.py`: `cluster` 19, `part` 10, `rep_cluster` 5, `clusters_own` 3, `mesh_cluster` 2, `chosen_cluster` 1, `cluster_space` 1, `voxel_clusters` 1 = 8 names with a witness; only `parts` has none there (0) and the comment says so and cites its real witness, `out["parts"] = sorted(...)` at ``4d19774`` controller:871 | **HELD** |
| F12 | :663-665 | "it refuses neither ``voxel_cluster``, ``mesh_clusters`` nor ``cluster_bounds``, and it rejects neither ``builder_version``, ``cluster_count`` nor ``cluster_summary``: those six are refused at the CLI reply door" | all six are members of `protocol.RETIRED_WIRE_KEYS` (`protocol.py:200-214`, table size 14) and none is in `facade.RETIRED_ROW_KEYS` (9 keys); the door that refuses them raises `RetiredWireNameError` from `refuse_retired_key` | **HELD** |
| F13 | protocol.py:196-199 <-> facade | the four B28 names are the facade's door, not the wire's | `rep_cluster`, `clusters_own`, `chosen_cluster`, `cluster_space`: present in `RETIRED_ROW_KEYS` (True x4), absent from `RETIRED_WIRE_KEYS` (False x4); NAMING.md:415 B28 lists the pair the bundle keys moved from | **HELD** |

## 4. What this round changed in the three files

Anchors in sections 1-3 are the merged state at `e11385d`, because that is the text under
verification; the corrected blocks shift them by a handful of lines (the accessor sentence this
round leaves alone, for instance, moved from :193-194 to :206-208).

Comment prose only.  No label template, no refusal sentence, no identifier, no statement moved:

    $ git diff --stat e11385d..HEAD -- atreeviewer/
     atreeviewer/cli/protocol.py   | 52 +++++++++++++++++++++++++++----------------
     atreeviewer/core/container.py | 12 +++++-----
     atreeviewer/ui/facade.py      | 17 +++++++-------
     3 files changed, 49 insertions(+), 32 deletions(-)

protocol.py, five sentences (rows P1, P4, P5, P7, P8): fourteen -> thirteen names that were
reply keys, with `cluster_count` named as the one that was not; the six the rewriter left alone
are now listed as five witnessed plus one unwitnessed, instead of three of them being called
reply keys; the controller census now states its syntax and its per-file basis (14 keys in the
controller, 19 across the three writer files, 0 for `voxel_cluster`, whose eight controller hits
are the two longer spellings); the replay volume is the grammar-matched one (51 of 105 served
replies, 13 distinct keys) with the four commands that carry them; and the resource/fallback
contribution is stated as the `cluster_count` method whose value went out under the two names
the table also refuses.

container.py, one sentence (rows C1, C2): the enum is `ArrayIndex` with `kArray*` members, and
the two representation sections are the *builder's* `kArrayVoxelClusterIndices`/`kArrayClusters`
while `voxel_representation_indices`/`representations` are the viewer's -- which is what the rest
of the same paragraph had been arguing.  The scanner now resolves those two names to the
authority by itself:

    atreeviewer/core/container.py:56 keep:upstream-name -- builder symbol,
      Builder/AssemblyTreeResources.cpp:45 enum kArrayVoxelClusterIndices (W2/W4)
    atreeviewer/core/container.py:56 keep:upstream-name -- builder symbol,
      Builder/AssemblyTreeResources.cpp:46 enum kArrayClusters (W2/W4)

facade.py, three clauses (rows F4, F6, F7, F8): 10.82 is landed in CONTRACT.md rather than
proposed, NAMING.md is adjudicated and binding rather than a proposal, A42 landed the `lod_index`
spelling rather than arguing for it, and the error is non-decreasing along the ladder rather than
rising, since 95 of the 2732 spans repeat their coarse-end value.

## 5. Gate state after the change, and what this round could not close

    $ py tools/_rename.py --gate ; echo rc=$?
      allowlisted old words, each row with a reason and an owner  2922
      kept but unexplained -- add a row to ALLOWLIST                0
      todo -- actionable                                            0
      rows used / rows in the table                             23 / 27
      residue        0  retired vocabulary the tree still uses (none)
      gate: no actionable hits remain
      gate: the audit's split -- domain residue 0 in 0 files, retained technical names 2918,
            deferred 4, unexplained 0
      gate: policy names judged by scope -- violation 0 / exempt 15 / ambiguous 0 / none 9
      gate: 4 allowlist rows tolerate nothing: W-POLICY-A42, W-NAMING-PRODUCT,
            W-HISTORY-CORE, W-HISTORY-UI
            delete them: py tools/_rename.py --drop W-POLICY-A42,W-NAMING-PRODUCT,
                         W-HISTORY-CORE,W-HISTORY-UI --apply
      gate: cross-references resolve -- every role target names a live identifier and every
            file:line anchor sits inside its file
      gate: outward copy: 1343 strings in 35 files, 60555 characters,
            fingerprint 2a5bbe44ca8133ce
      gate: outward copy matches the frozen point (2a5bbe44ca8133ce), 1343 strings
      rc=1

The exit code is not a claim of this round and it is not a regression: the same command on the
same three files at `e11385d` reports the same four rows and the same rc=1 (see the baseline run
pasted in the round report).  What changed is the deferred column: 15 sites at the base, 4 now,
and the 4 that remain are `W-NAMING-TESTS` (1) and `W-ANNOT-TESTS` (3), both dev5's.  Every
dev3-owned row is now empty, which is the state the gate itself says should be deleted.  Dropping
them edits `tools/_rename.py`, which this round does not own, so the closure needs dev2 to run
the printed command.

    $ py tools/_ladder_scan.py --gate | tail -2
      10.79 check: 5476 nodes, 5476 ladders, 0 findings
        both readers return the stored span, label from stored position, mesh last      rc=0

    $ py tools/check_ascii.py .
      ASCII check ok: 134 file(s) clean
    $ py tools/check_py310.py
      Python 3.10 check ok: 100 file(s) clean

    $ py tests/selftest.py --quick --quiet        # 16 suites
      suite test_static_checks   2820 ms   17 pass  1 fail  0 error  0 skip
      (all other suites 0 fail 0 error)

`test_static_checks.test_no_machine_absolute_paths` fails, and it is not this round's file:

    docs/review/w5_dev4_range_law.py:24 C:/Users/
    docs/review/w5_dev4_replica_stability.txt:13 C:/Users/
    docs/review/w5_dev4_shape_gap.py:25 C:/Users/

`git log --oneline -1 -- docs/review/w5_dev4_range_law.py` prints `e11385d`, so the three
offenders came in with the round-5 recovery and belong to dev4.  The check scans
`.py/.wgsl/.toml/.txt` and not `.md`, so this document's own absolute paths are not a fourth
offender -- but the same three files are why `--quick` exits 1 today, and dev4 should be told.

### Things found false or thin that this round did not change

| finding | why it stayed |
| --- | --- |
| The `W-HISTORY-UI` and `W-HISTORY-CORE` rows describe their basis as "next merge: dev3 verifies the two refusal-table comments", and the `W-HISTORY-UI` row anchors `protocol.py:194` -- six lines off in the merged file, at :194 the merged file is prose inside the sentence about `node_mesh_cluster`, whose accessor claim sits at :193-194 and :198; the row's own anchor lands one line into that sentence either way | the rows live in `tools/_rename.py` (dev2).  Verified here so dev2 can drop them; an anchor fix would be an edit to a file this round may not touch |
| `docs/NAMING.md` A42 still reads "the six locals still spelled `rank` are dev3's `facade.py` and dev5's `test_core_format.py`, deferred as W-POLICY-A42" -- dev3's half is empty (the scanner judges policy names by scope with "violation 0", and the row tolerates nothing in `facade.py`) | `docs/NAMING.md` is dev2's; recorded so the row and the doc can be dropped together |
| `docs/NAMING.md` still carries a "nothing here is applied to product code yet" style line next to a Status line that reads "adjudicated and binding" | same ownership; the facade correction in section 4 removed the product-side half of the confusion |
| `docs/order_impact.md:28` dates its own table 2026-12-13 while `facade.py:982` says the figures were re-measured 2026-12-14 | both are true -- the numbers did not move between the two dates -- and the doc is dev1's.  Left alone rather than "fixed" to a date that would then disagree with the re-bake note above it |
| `tools/_ladder_scan.py` reports 5476 nodes against this document's 5460 | different bases, both correct: 5460 is the four shipped files counted off the bytes, 5476 is what the gate's file set covers.  No comment in the tree equates them, so nothing was corrected |
| No `CODE-IS-WRONG` verdict was reached in any of the 37 claims | nothing to escalate: the behaviour the comments describe is the behaviour the shipped bytes and the authority specify |

### Uncovered by this round

* The pre-rename `4d19774` replay reached 13 of 14 wire names; `cluster_count` remains unverifiable
  on a stream because the name was never one, so its refusal stays a rule rather than a record.
* `RETIRED_ROW_VALUES` (facade.py:696-698, one entry, `space: {part: local}`) was checked for
  membership only; the dispatch named the provenance paragraph, not the value table, and the
  value ruling itself is CONTRACT.md's 10.5x territory (dev8).
* The `bf5df80^` build's `describe`/`channel` replies were replayed for their keys, not for their
  values; a value-level diff of the two grammars is dev4/dev5 test territory and this round was
  told not to add test time.
* Section 0's authority path correction was applied to this document only.  If any tracked file
  elsewhere cites `Desktop/Projects/GitHub/ARP`, that citation is unverifiable on this machine and
  was not searched for exhaustively.

## 6. The probes behind the numbers, and their disposal

Five scratch probes produced every figure above.  They ran from `worktrees/dev3` or the
extracted old tree, read nothing but the shipped and archived assets, and are deleted with the
`%TEMP%` scratch that held them -- the method is written out so the next reader can rebuild any
of them from the section that cites it:

| probe | what it did | section |
| --- | --- | --- |
| counts of one word at a commit | `git show <commit>:<file>`, then three explicit bases: word-boundary, exact quoted string literal, and `["name"]` assignment | 1 |
| per-name key census | `git show <commit>:<file>` for the four writer files, counting only `"name":` and `["name"]`, so prose cannot inflate a number | 1 |
| reply replay | `git archive c04c55f \| tar -x` into a scratch dir, run that build with `--cli --json-stdio --stub-renderer --commands <list>`, decode every line twice from the merged tree -- once with `strict_loads`, once leniently -- and compare the door's answer with the payload's own key set | 1 |
| byte ladder census | `atreeviewer.core.container.read_container` + `array_views` only, no model and no facade: walk `voxel_index_offset`/`voxel_index_count` into `representations`, read `lod_error`, and count spans, descents, coarse-end ties, fine-end ties and the per-leaf / per-internal level histograms | 2, 3 |
| v3 comparison reader | the same extraction for `3e7734b`, whose `HEADER_SIZE` is 240 and whose `INSTANCE_DTYPE` starts with `part_index`, run against the archived format 3 tier D | 2 |

One correction of method is worth keeping in the record rather than only in the commit message:
the first replay used a command list written against the current grammar, so the old build
answered most of it with `unknown command`, and the 8 keys that pass reported are a measurement
of the probe.  Replayed on the old build's own served commands the same door named 13.  A replay
proves the door, not the wire, unless the commands are the wire's own.
