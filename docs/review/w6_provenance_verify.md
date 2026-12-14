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
       debug_overlay.py:79  "cluster_bounds": (1.00, 0.40, 0.80, 1.0),                        # a palette key
    == voxel_cluster ==
       channels.py:627      "voxel_cluster": bool(voxel) if voxel is not None else None,     # a reply key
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
`assets/yoshino_cherry_01/2026.6.5/` (`A B C D`, 25 reply lines each) and that build's own
synthetic fixture -- `ensure_default_asset` in that build's
`tests/fixtures/synth_assets.py` -- written into `tiny_tree.atree` (8016 bytes) and loaded
the same way. Each line was decoded by the merged tree's
`atreeviewer.cli.protocol.strict_loads`, then compared against the payload's own key set:

    A   lines=25 refused=6 keys=builder_version cluster cluster_bounds clusters mesh_clusters parts voxel_cluster_indices voxel_clusters
    B   lines=25 refused=6 keys=builder_version cluster cluster_bounds clusters mesh_clusters parts voxel_cluster_indices voxel_clusters
    C   lines=25 refused=6 keys=builder_version cluster cluster_bounds clusters mesh_clusters parts voxel_cluster_indices voxel_clusters
    D   lines=25 refused=6 keys=builder_version cluster cluster_bounds clusters mesh_clusters parts voxel_cluster_indices voxel_clusters
    SYN lines=25 refused=6 keys=builder_version cluster cluster_bounds clusters mesh_clusters parts voxel_cluster_indices voxel_clusters
    UNION lines=125 refused=30 distinct-table-keys=8
    witnessed  -> builder_version cluster cluster_bounds clusters mesh_clusters parts voxel_cluster_indices voxel_clusters
    unwitnessed -> cluster_count cluster_summary mesh_cluster part published_cluster voxel_cluster
    accepted although carrying a table key: 0
    refused although carrying none: 0
    table size: 14

`SYN` is the old build's own synthetic fixture. The per-session key set is identical across
all five sessions because the same 25 commands run on each: refusal stops at the first
retired key a line carries, so a line is counted once, while the key set here is read off
the decoded payload.

Which reply carried which key, from the same capture (first occurrence, tier A):

    builder_version -> cmd info      | cluster_bounds -> cmd stats
    mesh_clusters   -> cmd load      | parts              -> cmd info
    voxel_clusters  -> cmd load      | voxel_cluster_indices -> cmd info
    clusters        -> cmd load      | cluster            -> cmd representations

### Verdicts for protocol.py

| # | anchor | quoted text | authority / evidence | verdict |
| --- | --- | --- | --- | --- |
| P1 | :162-163 | "what this table refuses are the fourteen names that were reply keys at ``4d19774``" | table size is 14 (:200-214), but the census gives a key witness for 11 of them; `cluster_count`, `voxel_cluster`, `cluster_bounds` have none in the writer files. `voxel_cluster` does exist as a reply key in `channels.py:627`, `cluster_bounds` as a palette/layer key in `debug_overlay.py:79` and the replay, `cluster_count` as neither | **CORRECTED** |
| P2 | :163-165 | "the commit's ``protocol.py`` carries none of them as a key, so the side this door refuses never wrote them" | census column `protocol.py` = 0+0 for all 14; the only old word in that file at that commit is `cluster_bounds` as a `DEBUG_LAYERS` tuple member (:78), which is a grammar token and is refused today by `RETIRED_COMMAND_WORDS:281` | **HELD** |
| P3 | :165-166 | "``tools/_apply_naming.py`` applied 8 of the 14 as ``KEYS``" | `tools/_apply_naming.py:153-162` lists exactly `cluster`, `clusters`, `part`, `parts`, `mesh_cluster`, `voxel_cluster`, `voxel_clusters`, `mesh_clusters` = 8, all present in the table | **HELD** |
| P4 | :167-170 | "this table also refuses the six the rewriter left alone -- ``builder_version``, ``cluster_bounds`` and ``cluster_count`` are refused as reply keys, as are ``cluster_summary``, ``published_cluster`` and ``voxel_cluster_indices``" | the set is exactly table minus `KEYS` = those six; the clause "are refused as reply keys" is true of `builder_version`, `cluster_summary`, `published_cluster`, `voxel_cluster_indices`, `cluster_bounds` (layer-key map on the `stats` reply, witnessed in the replay), and false of `cluster_count` | **CORRECTED** (one clause) |
| P5 | :171-173 | "it wrote ``cluster`` 19 times, ``part`` 9 and ``voxel_cluster`` 8 in ``atreeviewer/cli/controller.py``" | controller.py alone: cluster 6+8=14, part 2+0=2, voxel_cluster 0. 19 is the three-file total for `cluster` (14+2+3); nothing yields 9 for `part` (3 across those files, 8 tree-wide) and `voxel_cluster` never appears as a bare key anywhere except `channels.py:627` | **CORRECTED** |
| P6 | :174-178 | "A ``None`` value is a key the rename deleted rather than moved: ... no column in a format 4 container (B07, B14) or no field in the fixed header (B15), whose size and per field offsets are dev6's single source (``HEADER_SIZE`` and the derived ``HEADER_FIELD_OFFSETS``, cross-checked against ``DOCUMENTED_OFFSETS`` at import)" | `container.py:34` `HEADER_SIZE = 168`, `:114` `assert HEADER_DTYPE.itemsize == HEADER_SIZE`, `:122` `HEADER_FIELD_OFFSETS = _field_offsets()`, `:126-160` `DOCUMENTED_OFFSETS` + the two import-time asserts. `HEADER_DTYPE` (`:88-112`) has no `builder_version` field; `ARRAY_ELEMENT_SIZES` (`:84`) has
`52` at the instances position, which matches `static_assert(sizeof(PackedInstance) == 52)`
(Resources.h:37), whose two members are the matrix and the scale only -- no part column | **HELD** |
| P7 | :182-185 | "Thirteen of the fourteen have been seen on a real reply stream: ... refused 10 of 24 replies and named 13 distinct retired keys, with no line that carries a retired key accepted and no clean line refused" | the replay measures 30 refused of 125 lines and **8** distinct table keys on the refused payloads. The perfect-match half is exactly true: 0 accepted-with-key, 0 refused-without-key | **CORRECTED** (counts) / **HELD** (coverage property) |
| P8 | :186-188 | "``cluster_count`` is the exception, and this table refuses it defensively rather than measurably: at ``4d19774`` ``atreeviewer/core/resource.py`` and the fallback reader wrote it" | they did not write it as a key: `resource.py:271 def cluster_count`, `_fallback.py:958 def cluster_count`, `model.py:270` `__slots__`. The count they computed went out under `clusters` and `mesh_clusters` (`resource.py:780,782`). The defensive refusal is still right, for a different reason | **CORRECTED** |
| P9 | :191-193 | "It refuses neither ``part_index`` nor ``mesh_cluster_index``: those are dtype field reads inside the controller (3 hits at ``4d19774``)" | exactly 3: `controller.py:871` `instances["part_index"]`, `:989` `instances["part_index"]`, `:980` `_row_int(row, "mesh_cluster_index")`. The authority agrees they are columns, not wire keys: `partIndex` exists only builder-side (`ATreeBuilder.h:38`, `AssemblyTree.cpp:34`), and `meshClusterIndex` is a `PackedNode` field (Resources.h:63) | **HELD** |
| P10 | :193-194 | "it refuses ``node_mesh_cluster`` because the resource exposed that one as an accessor rather than as a key the wire carried" | `resource.py:299` and `_fallback.py:1004` both `def node_mesh_cluster`; the 0 key witnesses above confirm it never crossed as a key | **HELD** |
| P11 | :196-199 | "this table refuses neither ``rep_cluster``, ``clusters_own`` nor ``chosen_cluster``, and it refuses no ``cluster_space`` here ... ``atreeviewer.ui.facade`` is the door that refuses those four names" | none of the four is in `RETIRED_WIRE_KEYS` (:200-214); all four are in `facade.RETIRED_ROW_KEYS` (section 3) | **HELD** |
