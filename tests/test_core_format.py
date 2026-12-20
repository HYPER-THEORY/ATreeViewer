"""Tests for the .atree container, decoder and data model (owner: dev1).

Run directly, no pytest needed::

    python tests/test_core_format.py

Assertions run against the shipped assets resolved through
``atreeviewer._deps.assets_dir`` plus hand computed bit level expectations. The
shipped files carry no tangents, one UV set and no vertex colors, so the
attribute combinations the viewer has to survive come from dev4's synthetic
asset writer in ``tests/fixtures``, which is consumed here as a black box.
"""

from __future__ import annotations

import ast
import dataclasses
import json
import os
import subprocess
import sys
import tempfile
import time
import unittest
from pathlib import Path
from typing import Dict, Optional, Tuple

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))
FIXTURES_DIR = ROOT / "tests" / "fixtures"
if str(FIXTURES_DIR) not in sys.path:
    sys.path.insert(0, str(FIXTURES_DIR))

import numpy as np  # noqa: E402

from atreeviewer import _deps  # noqa: E402
from atreeviewer.core import container as C  # noqa: E402
from atreeviewer.core.container import K_INVALID_INDEX  # noqa: E402
from atreeviewer.core import decode as D  # noqa: E402
from atreeviewer.core import materials as M  # noqa: E402
from atreeviewer.core.camera import OrbitCamera  # noqa: E402
from atreeviewer.core.errors import (  # noqa: E402
    AtreeError,
    AtreeFormatError,
    AtreeIoError,
)
from atreeviewer.core.materials import (  # noqa: E402
    DEFAULT_ALPHA_CLIP,
    MaterialParams,
    MaterialTable,
)
from atreeviewer.core import model as MODEL  # noqa: E402
from atreeviewer.core.model import (  # noqa: E402
    REP_KIND_NAMES,
    REP_MESH,
    REP_NONE,
    REP_VOXEL,
    Geometry,
    HierarchyIndex,
    HierarchyProjection,
    RepresentationId,
    transform_positions,
)
from atreeviewer.core.resource import (  # noqa: E402
    AtreeResource,
    find_assets,
    representation_dict,
)

ASSETS = _deps.assets_dir()
FILES = {
    "A": "Tree_Yoshino_Cherry_01_A.atree",
    "B": "Tree_Yoshino_Cherry_01_B.atree",
    "C": "Tree_Yoshino_Cherry_01_C.atree",
    "D": "Tree_Yoshino_Cherry_01_D.atree",
}

# ---------------------------------------------------------------------------
# v5 wire names
#
# Round 3 retired the last of the representation vocabulary (docs/NAMING.md rows A01,
# A02, A122, B06, B13, B20, B27), and it left two kinds of name behind. A payload array
# slot and a PackedNode field position are facts docs/FORMAT.md defines by *index*, so
# this module reaches them through the container's own tables instead of spelling them:
# the identifiers are the rename's to improve, the order is not. A dict key has no index
# to fall back on, so the key is spelled once here with the name the ruling gives it and
# every assertion goes through the constant.
#
# The index is the assertion: ``ARRAY_NAMES`` order is the payload order (FORMAT 2), so
# slot 4 is the representation row table and slot 3 the node's voxel id run whatever they
# are called. One name is not reachable that way, because the reader's attribute and the
# array's label came apart:
# ---------------------------------------------------------------------------
#: A01 leaves the payload label of slot 4 as ``representations``, which is the
#: ``representations(node)`` method on the reader, while A43/A14 publish the row
#: table itself as the attribute ``representation_rows``. Two different names for
#: two different members, so this one is spelled rather than read off the slot.
REPRESENTATION_ROWS = "representation_rows"
VOXEL_ROW_ID_RUN = C.ARRAY_NAMES[3]         # A02: the voxel id run, slot 3
NODE_MESH_FIELD = C.NODE_DTYPE.names[9]     # A122: the node's single mesh row, field 9
#: FORMAT 5 replaced the v4 ``flags`` bit test with a plain ``type`` column: 0 is a mesh
#: row and 1 is a voxel row. Both spellings come from the reader, not from this file.
REPRESENTATION_DTYPE = C.REPRESENTATION_DTYPE
REPRESENTATION_TYPE_MESH = C.REPRESENTATION_TYPE_MESH
REPRESENTATION_TYPE_VOXEL = C.REPRESENTATION_TYPE_VOXEL
KEY_ROW = "representation_index"            # B06: the row key inside every rep shaped reply
FACADE_ROW_KEYS = (                          # B27, the 10.1 boundary freeze
    "node",
    KEY_ROW,
    "kind",
    "label",
    "lod_error",
    "is_voxel",
    "space",
)


def rep_rows(res):
    # type: (AtreeResource) -> np.ndarray
    """The representation row table of a resource, read by its reader attribute name."""
    return getattr(res, REPRESENTATION_ROWS)


def rep_count(res):
    # type: (AtreeResource) -> int
    """How many representation rows the asset holds."""
    return rep_rows(res).shape[0]


def voxel_ids(res):
    # type: (AtreeResource) -> np.ndarray
    """The flat run of voxel representation ids the node table ranges point into."""
    return getattr(res, VOXEL_ROW_ID_RUN)


#: The per row columns of ``HierarchyProjection`` this suite freezes (NAMING A28 and
#: A30..A36). The rename has landed, so each column has exactly one spelling; the
#: tuple lists the owed names, it translates nothing.
PROJECTION_COLUMNS = (
    "rep_index",
    "reps_own",
    "reps_subtree",
    "representation_triangles",
    "representation_voxels",
    "representation_bricks",
    "representation_elements",
    "representation_is_voxel",
)


def column(holder, name):
    # type: (object, str) -> np.ndarray
    """One projection column by its frozen name."""
    return getattr(holder, name)


def column_name(holder, name):
    # type: (object, str) -> str
    """The spelling of a projection column, refused when the build lacks the column.

    Tests that iterate over column *names* (shape and dtype freezes) need the name and
    the value separately. Round 3 froze one spelling per column, so the only question
    left is whether the build carries it at all.
    """
    if name not in PROJECTION_COLUMNS and not hasattr(holder, name):
        raise KeyError("unknown column: %s" % name)
    return name


#: ``HierarchyIndex`` columns this suite reads (NAMING A18 and A19). A19 renamed the
#: column without changing its shape: the per-row owner is still one int per
#: representation row, so the index arithmetic below is unaffected.
INDEX_COLUMNS = ("representation_space", "representation_owner_node")


def index_column(index, name):
    # type: (object, str) -> np.ndarray
    """One HierarchyIndex column by its frozen name (A18, A19)."""
    if name not in INDEX_COLUMNS:
        raise KeyError("unknown HierarchyIndex column: %s" % name)
    return getattr(index, name)


def node_mesh_field(row):
    # type: (np.void) -> int
    """A node's mesh representation index, by PackedNode field position (A122)."""
    return int(row[NODE_MESH_FIELD])


def node_mesh_row(res, node):
    # type: (AtreeResource, int) -> Optional[int]
    """The mesh row a node names, or None for the sentinel.

    Read straight off the node record rather than through ``node_mesh_representation``,
    because docs/NAMING.md B20 deletes the key that method's name came from while the
    record field is fixed by docs/FORMAT.md 4.
    """
    value = node_mesh_field(res.nodes[int(node)])
    return None if value == int(K_INVALID_INDEX) else value


def _coarsest(reps):
    # type: (list) -> object
    """The coarsest of an LOD band: greatest lod_error, ties to the smallest LOD index.

    This is the ruling of docs/CONTRACT.md 10.80 written out as an expression, on the
    list in the order the container stored it (the stored order and the mesh-last append
    are 10.79). It shares no code with the viewer, which
    is the point: a viewer that sorts the band the other way round picks a different
    row here instead of agreeing with itself.
    """
    return min(enumerate(reps), key=lambda pair: (-pair[1].lod_error, pair[0]))[1]


def _finest(reps):
    # type: (list) -> object
    """The finest of an LOD band: least lod_error, ties to the smallest LOD index."""
    return min(enumerate(reps), key=lambda pair: (pair[1].lod_error, pair[0]))[1]


def row_id(entry):
    # type: (dict) -> int
    """The representation index a rep shaped dict names (B06).

    B06 froze a single row key, so a reply without it breaks the contract and raises
    KeyError here instead of being read through a retired second name.
    """
    return int(entry[KEY_ROW])


#: The ``AtreeResource`` queries docs/NAMING.md 3.1 lists (A50, A51, A57, A59, A91 and
#: the 3.1 table). Round 3 retired the old spellings with no replacement, so the suite is
#: frozen on these names: ``facade`` below reads the member or reports the gap.
FACADE_METHODS = (
    "representation_count",
    "representation",
    "is_voxel_representation",
    "representation_space",
    "material_ids_of_representation",
    "node_mesh_representation",
    "node_voxel_representations",
    "representation_summary",
)


def facade(res, new_name):
    # type: (AtreeResource, str) -> object
    """One resource query by its frozen name (NAMING.md 3.1).

    A missing query is refused with an AssertionError rather than an AttributeError, so
    a member the rename owes reads as a missing contract entry in the failure output.
    There is no second spelling to fall back to: the ruling retired them.
    """
    bound = getattr(res, new_name, None)
    if bound is None:
        raise AssertionError("AtreeResource has no %s (NAMING.md 3.1)" % new_name)
    return bound


def row_of(obj):
    # type: (object) -> int
    """The representation row a pick or a decoded Geometry names (NAMING A11, A12).

    ``RepresentationId.representation_index`` and ``Geometry.representation_index``
    carry the payload row index, and they are the only spellings left after A11/A12.
    """
    return int(obj.representation_index)


def pick_args(*args):
    # type: (*int) -> object
    """A RepresentationId built positionally, so a field rename cannot break the call.

    A11 renames the second field; ``dataclasses`` gives the live spelling, and the test
    still constructs a real pick rather than a stand-in.
    """
    import dataclasses

    names = [field.name for field in dataclasses.fields(RepresentationId)]
    return RepresentationId(**dict(zip(names, args)))


#: Q1 of docs/NAMING.md is settled on ``"local"`` and A10 left the assembly value
#: alone, so the suite reads both from the module that owns them: the assertions are
#: about which space a row is in, and a file that writes the retired tag is a broken
#: fixture rather than a second accepted spelling.
LOCAL_SPACE = MODEL.SPACE_LOCAL
ASSEMBLY_SPACE = MODEL.SPACE_ASSEMBLY


def class_attr(cls, new_name):
    # type: (type, str) -> str
    """Check this class carries a facade query, and say so by its frozen name.

    Tests that patch or list members by name need the spelling rather than the value.
    A11 removed the old member names outright, so a class without the query is a real
    gap and is reported under the name the contract owes.
    """
    if not hasattr(cls, new_name):
        raise AssertionError("%s has no %s (NAMING.md 3.1)" % (cls.__name__, new_name))
    return new_name


def owner_nodes(res):
    # type: (AtreeResource) -> dict
    """``{representation row: ascending node ids}`` read off the node table alone.

    This is the CSR docs/NAMING.md 3.3 says ``representation_nodes`` is built from:
    every ``mesh_representation_index`` plus every
    ``[voxel_index_offset, +voxel_index_count)`` span of the voxel id run. Recomputing
    it here instead of calling the method is the point -- the ownership assertions then
    compare the viewer against the bytes, not against itself.
    """
    out = {}  # type: dict
    ids = voxel_ids(res)
    for node in range(len(res.nodes)):
        row = res.nodes[node]
        mesh = node_mesh_row(res, node)
        if mesh is not None:
            out.setdefault(mesh, []).append(node)
        start = int(row["voxel_index_offset"])
        for step in range(int(row["voxel_index_count"])):
            out.setdefault(int(ids[start + step]), []).append(node)
    return out


# The node summary keys are viewer contract: adding a key is allowed, renaming or
# dropping one breaks the UI inspector and the CLI describe output. This is the
# format 5 set: the boundary refuses ``part`` outright (NAMING B20, because the 52 byte
# instance record has no source index and nothing else states it), and the two keys that named the
# retired representation vocabulary take the new names.
NODE_SUMMARY_KEYS = {
    "node",
    "leaf",
    "child0",
    "child1",
    "instance",
    "mesh_representation",
    "voxel_representations",
    "voxel_levels",
    "mip_level",
    "lod_error",
    "parent_lod_error",
    "bounds",
    "lod_sphere",
    "representations",
    "representation_labels",
    "default_representation",
    "space",
}

# The representation summary follows the sibling key set rule of contract 10.6, with
# B06/B17's row key renamed. Two of the counts are easy to confuse, so they are
# pinned by name here: ``elements`` is the length of ``Geometry.element_material``,
# one entry per triangle for a mesh row and one entry per 4x4x4 brick for a voxel
# row (contract 3 and 10.12), so it is NOT the voxel count. ``material_runs`` is the
# number of ``material_ranges`` records of the row; ``materials`` is the
# deduplicated id list those runs reference.
REPRESENTATION_SUMMARY_KEYS = {
    "representation_index",
    "node",
    "label",
    "kind",
    "space",
    "lod_error",
    "vertices",
    "triangles",
    "indices",
    "voxels",
    "bricks",
    "elements",
    "attribute_stride",
    "owner_node",
    "owner_instance",
    "materials",
    "material_runs",
    "material_names",
    "has_tangents",
    "has_vertex_colors",
    "has_colors",
    "num_tex_coords",
    "uv_scale",
    "uv_bias",
}

# ``representation_summary`` was the only producer of the old name; keep one alias so the
# assertions below read as the contract, not as a search and replace.
REPRESENTATION_SUMMARY_KEYS = REPRESENTATION_SUMMARY_KEYS

REPRESENTATION_KEYS = {
    "node",
    KEY_ROW,
    "kind",
    "label",
    "lod_error",
    "is_voxel",
}

# Ground truth for the four shipped format 5 tiers. Every number was read off the bytes of
# the current bake by a standalone v5 struct walk (eleven counts, 56 byte representation
# record, 20 byte brick, one attribute stream), not from docs/FORMAT.md appendix A and not
# from the viewer these cases test. ``representations`` is the row count of one
# representation record, one row per mesh or voxel representation; ``mesh_rows`` is the
# subset whose ``type`` is 0. The split is the point of the column: a mesh row is one source
# mesh, and one source mesh is placed by many leaves, so the mesh row count is the count of
# distinct source meshes and not the leaf count. A and B carry seven, C and D three.
TRUTH = {
    "A": {"instances": 1181, "nodes": 2367, "representations": 1231,
          "mesh_rows": 7, "leaves": 1181, "payload": 71976932},
    "B": {"instances": 787, "nodes": 1579, "representations": 837,
          "mesh_rows": 7, "leaves": 787, "payload": 71139228},
    "C": {"instances": 618, "nodes": 1240, "representations": 639,
          "mesh_rows": 3, "leaves": 618, "payload": 9720896},
    "D": {"instances": 146, "nodes": 296, "representations": 167,
          "mesh_rows": 3, "leaves": 146, "payload": 8179312},
}

# The array table of each tier, straight off the header, weighted by the v5 element sizes
# (1, 52, 76, 4, 56, 12, 64, 12, 4, 20, 1). Stated per tier so a payload that agrees with
# its own header but not with the bake is still caught.
COUNTS = {
    "A": (108, 1181, 2367, 7292, 1231, 2407, 1231, 1362151, 5749113, 180974, 28568004),
    "B": (108, 787, 1579, 4701, 837, 1650, 837, 1362151, 5749113, 169142, 28114044),
    "C": (108, 618, 1240, 3426, 639, 1260, 639, 151558, 639228, 37004, 4373220),
    "D": (108, 146, 296, 779, 167, 324, 167, 151558, 639228, 21401, 3318444),
}

# Which representation rows are mesh rows, in table order, and how many leaves each one
# carries. Format 5 lays the table out one block per source mesh (mesh row, then its voxel
# ladder), so the mesh rows are spread through the head of the table rather than packed at
# 0, 1, 2.
MESH_ROWS = {
    "A": [0, 8, 15, 22, 28, 34, 40],
    "B": [0, 8, 15, 22, 28, 34, 40],
    "C": [0, 6, 12],
    "D": [0, 6, 12],
}
MESH_ROW_LEAVES = {
    "C": {0: 68, 6: 264, 12: 286},
    "D": {0: 18, 6: 27, 12: 101},
}
# Voxel rows the bake left with no voxels at all. FORMAT 5 writes a representation row for
# every level the splitter was asked for, including one that collapsed to nothing, so a
# reader that assumes ``num_voxels > 0`` on a voxel row dies on a shipped asset. Every one of
# these is a BVH proxy level at the tail of the table, which is where the coarsest levels are
# the emptiest: A loses one level on a leaf chain and five on its proxies.
EMPTY_VOXEL_ROWS = {
    "A": [1221, 1226, 1227, 1228, 1229, 1230],
    "B": [835, 836],
    "C": [636, 638],
    "D": [165, 166],
}
#: Voxel rows holding exactly one voxel. A row this thin has one alpha sample, so a claim
#: about the anisotropy lane varying cannot be made about it; naming the rows keeps that
#: exemption honest instead of leaving it to a length test that would also skip real cases.
SINGLE_VOXEL_ROWS = {
    "A": [1213, 1225],
    "B": [834],
    "C": [],
    "D": [],
}

_TIMINGS = []  # type: list

LZ4_FRAME_MAGIC = b"\x04\x22\x4d\x18"

# Wall clock ceiling for this module, from the stage 2 acceptance criteria. It is a
# hard assertion in main(), because a core suite nobody waits for never gets run.
SUITE_BUDGET_SECONDS = 10.0


def _record(label, seconds):
    # type: (str, float) -> None
    _TIMINGS.append((label, float(seconds)))


def assets_ready():
    # type: () -> bool
    return all((ASSETS / name).is_file() for name in FILES.values())


_CACHE = {}  # type: dict


def loaded(key):
    # type: (str) -> AtreeResource
    """One shared resource per asset, so the suite stays inside its time budget."""
    if key not in _CACHE:
        start = time.perf_counter()
        _CACHE[key] = AtreeResource.load(str(ASSETS / FILES[key]))
        _record("load %s" % key, time.perf_counter() - start)
    return _CACHE[key]


def fresh(key):
    # type: (str) -> AtreeResource
    start = time.perf_counter()
    res = AtreeResource.load(str(ASSETS / FILES[key]))
    _record("fresh load %s" % key, time.perf_counter() - start)
    return res


def patched(path, mutate):
    # type: (Path, object) -> bytes
    """Whole file bytes with the header patched, for failure path tests."""
    raw = bytearray(path.read_bytes())
    mutate(raw)
    return bytes(raw)


def synth():
    # type: () -> object
    """``(synth_assets, synth_atree)`` from dev4's fixture writer, or ``None``.

    The shipped assets have no tangents, one UV set and no vertex colors, so the
    attribute matrix and the hierarchy edge cases are only reachable through the
    synthetic writer. It is consumed as a black box and never modified here.
    """
    try:
        import synth_assets
        import synth_atree
    except ImportError:
        return None
    return synth_assets, synth_atree


SYNTH = synth()
NeedsSynth = unittest.skipIf(SYNTH is None, "synthetic asset writer is not present")


def write_combo_asset(synth_assets, synth_atree, directory, num_tex_coords, has_tangents,
                      has_vertex_colors, compress=True):
    # type: (object, object, Path, int, bool, bool, bool) -> object
    """One leaf with a mesh and two local space voxel levels, in a given attribute mix.

    Returns ``(path, builder)``. Four UV sets, zero UV sets, missing tangents and
    missing vertex colors are the combinations the shipped files never show.
    """
    builder = synth_atree.AtreeBuilder(
        num_tex_coords=num_tex_coords,
        has_tangents=has_tangents,
        has_vertex_colors=has_vertex_colors,
    )
    builder.add_material("MAT_PROBE_BARK")
    builder.add_material("MAT_PROBE_TWOSIDED_LEAF")
    mesh = builder.add_mesh_representation(
        synth_atree.MeshSpec(
            synth_assets.CUBE_POSITIONS,
            synth_assets.CUBE_TRIANGLES,
            [0, 0, 0, 0, 1, 1, 1, 1, 1, 1, 1, 0],
        )
    )
    levels = [
        builder.add_voxel_representation(
            synth_atree.VoxelSpec(0.5, synth_assets.pattern_bricks(2, 2, 0)), space=LOCAL_SPACE
        ),
        builder.add_voxel_representation(
            synth_atree.VoxelSpec(0.125, synth_assets.pattern_bricks(3, 2, 2)), space=LOCAL_SPACE
        ),
    ]
    group_id = builder.add_group(mesh, levels)
    # A v4 instance is a placement and nothing else: docs/FORMAT.md 4, and
    # ``synth_atree.add_instance`` refuses the v3 ``part_index`` argument outright.
    instance = builder.add_instance(
        synth_assets.make_transform(np.eye(3), (1.0, 2.0, 1.0), (0.5, 0.0, -0.25))
    )
    points = builder.world_positions(mesh)
    node = builder.add_node(
        instance_index=np.uint32(instance),
        mesh_representation_index=np.uint32(mesh),
        voxel_representations=list(levels),
        bounds_min=points.min(axis=0),
        bounds_max=points.max(axis=0),
        lod_sphere=np.array([0.0, 0.0, 0.0, 1.2], dtype=np.float32),
        lod_error=np.float32(0.5),
        parent_lod_error=np.float32(2.0),
        mip_level=np.uint32(0),
    )
    path = Path(directory) / ("combo_uv%d_t%d_c%d.atree" % (
        num_tex_coords, int(has_tangents), int(has_vertex_colors)))
    manifest = builder.write(str(path), compress=compress)
    manifest["node"] = int(node)
    manifest["mesh"] = int(mesh)
    manifest["levels"] = [int(v) for v in levels]
    # The caller passed (0.5, 0.125); the container stores the same two rows fine
    # to coarse, so LOD 0 is the 0.125 row. Anything downstream that names a level
    # by position asks for this instead of ``levels``.
    manifest["stored_levels"] = builder.chain_of_node(node)
    return path, manifest


def write_rules_asset(synth_assets, synth_atree, directory, compress=False):
    # type: (object, object, Path, bool) -> object
    """A tree holding every ``default_representation`` case at once.

    Node 0 is a branch with one assembly proxy, node 1 a branch with no geometry,
    node 2 a leaf owning a mesh plus two voxel levels, node 3 a leaf with voxel
    levels only and node 4 a leaf with nothing. Returns ``(path, ids)``.
    """
    builder = synth_atree.AtreeBuilder(
        num_tex_coords=1, has_tangents=False, has_vertex_colors=False
    )
    builder.add_material("MAT_RULES")
    mesh = builder.add_mesh_representation(
        synth_atree.MeshSpec(
            synth_assets.TETRA_POSITIONS,
            synth_assets.TETRA_TRIANGLES,
            [0, 0, 0, 0],
        )
    )
    fine = builder.add_voxel_representation(
        synth_atree.VoxelSpec(0.1, synth_assets.pattern_bricks(1, 1, 1)), space=LOCAL_SPACE
    )
    coarse = builder.add_voxel_representation(
        synth_atree.VoxelSpec(0.8, synth_assets.pattern_bricks(1, 1, 4)), space=LOCAL_SPACE
    )
    proxy = builder.add_voxel_representation(
        synth_atree.VoxelSpec(2.0, synth_assets.pattern_bricks(1, 1, 5)), space=ASSEMBLY_SPACE
    )
    group_id = builder.add_group(mesh, [coarse, fine])
    instance = builder.add_instance(
        synth_assets.make_transform(np.eye(3), (1.0, 1.0, 1.0), (0.0, 0.0, 0.0))
    )
    points = builder.world_positions(mesh)
    box = {"bounds_min": points.min(axis=0), "bounds_max": points.max(axis=0)}
    root = builder.add_node(
        child0=np.uint32(1),
        child1=np.uint32(4),
        voxel_representations=[proxy],
        lod_error=np.float32(2.0),
        parent_lod_error=np.float32(1e10),
        **box
    )
    bare = builder.add_node(
        child0=np.uint32(2),
        child1=np.uint32(3),
        lod_error=np.float32(0.8),
        parent_lod_error=np.float32(2.0),
        **box
    )
    mesh_leaf = builder.add_node(
        instance_index=np.uint32(instance),
        mesh_representation_index=np.uint32(mesh),
        voxel_representations=[coarse, fine],
        lod_error=np.float32(0.8),
        parent_lod_error=np.float32(0.8),
        **box
    )
    voxel_leaf = builder.add_node(
        instance_index=np.uint32(instance),
        voxel_representations=[coarse, fine],
        lod_error=np.float32(0.8),
        parent_lod_error=np.float32(0.8),
        **box
    )
    empty_leaf = builder.add_node(
        lod_error=np.float32(0.0), parent_lod_error=np.float32(0.8), **box
    )
    path = Path(directory) / "default_rules.atree"
    builder.write(str(path), compress=compress)
    ids = {
        "root": root,
        "bare": bare,
        "mesh_leaf": mesh_leaf,
        "voxel_leaf": voxel_leaf,
        "empty_leaf": empty_leaf,
        "mesh": mesh,
        "coarse": coarse,
        "fine": fine,
        "proxy": proxy,
    }
    return path, ids


@unittest.skipUnless(assets_ready(), "test assets are not present")
def representation_has_brick(res, representation_index, brick_row):
    # type: (AtreeResource, int, int) -> bool
    """True when one global brick row falls inside the row's packed brick span.

    The brick array is shared by every representation of the resource, so a per row
    check has to translate the row's ``brick_offset`` first; reading the table
    directly is the only way to know which rows a representation owns.
    """
    rec = rep_rows(res)[representation_index]
    start = int(rec["brick_offset"])
    return start <= int(brick_row) < start + int(rec["num_bricks"])


def representation_material_ranges(res, representation_index):
    # type: (AtreeResource, int) -> np.ndarray
    """The material_ranges rows one representation owns, read from the public views.

    ``representation_summary`` reports the deduplicated ids and the run count. The
    run records are only reachable through the array views, and they are the
    independent witness for the element count: contract 3 requires the ranges of a
    representation to tile its element column exactly, so summing ``num_elements``
    must reproduce ``elements`` in the units of the representation (triangles for a
    mesh, bricks for a voxel).
    """
    rec = rep_rows(res)[representation_index]
    first = int(rec["first_material_range"])
    count = int(rec["num_material_ranges"])
    return res.material_ranges[first : first + count]


class HeaderLayoutTest(unittest.TestCase):
    def test_header_is_exactly_168_bytes(self):
        # type: () -> None
        # docs/FORMAT.md 2: the format 5 header is 168 bytes. The eleven counts end at
        # byte 164 and the last four bytes are neither named nor read, so the table
        # width is the length of ARRAY_NAMES while the header width stays HEADER_SIZE.
        self.assertEqual(C.HEADER_DTYPE.itemsize, 168)
        self.assertEqual(C.HEADER_SIZE, 168)
        self.assertEqual(C.MAGIC, b"ATRE")
        self.assertEqual(C.CONTAINER_VERSION, 2)
        self.assertEqual(C.SUPPORTED_FORMAT_VERSIONS, (5,))

    def test_documented_field_offsets(self):
        # type: () -> None
        for name, offset in C.DOCUMENTED_OFFSETS.items():
            self.assertEqual(C.HEADER_FIELD_OFFSETS[name], offset, "offset of " + name)
        # FORMAT 2 has no tail pad slot: the eleven counts end at byte 164 and the four
        # bytes that close the 168 byte header belong to no array, so the reader names
        # the table by its length rather than by the header width.
        self.assertNotIn("tail_pad", C.HEADER_FIELD_OFFSETS)
        self.assertEqual(C.HEADER_FIELD_OFFSETS["counts"], 120)
        self.assertEqual(len(C.ARRAY_NAMES), 11)
        self.assertEqual(
            C.HEADER_FIELD_OFFSETS["counts"] + 4 * len(C.ARRAY_NAMES), 164
        )
        self.assertEqual(C.HEADER_SIZE - 164, 4, "four header bytes past the counts")

    def test_the_four_bytes_past_the_counts_are_zero(self):
        # type: () -> None
        """The v5 tail pad is unused, and every shipped asset leaves it zeroed.

        FORMAT 5 shortened the array table to eleven counts, which end at byte 164 of a 168
        byte header. The builder's ``Resources`` has no field there, so the four bytes are
        whatever the frame happened to hold; a bake that started writing something into them
        would make the header mean two different things at the same offset. The reader names
        no field at 164, so the only honest check is against the bytes on disk.
        """
        for key in FILES:
            blob = (ASSETS / FILES[key]).read_bytes()[: C.HEADER_SIZE]
            self.assertEqual(len(blob), C.HEADER_SIZE, key)
            self.assertEqual(
                bytes(blob[164:168]), b"\x00\x00\x00\x00",
                "%s carries %r in the four bytes past the array table" % (key, bytes(blob[164:168])),
            )

    def test_element_sizes_match_structured_dtypes(self):
        # type: () -> None
        self.assertEqual(C.ARRAY_ELEMENT_SIZES[0], 1)
        self.assertEqual(C.ARRAY_ELEMENT_SIZES[1], C.INSTANCE_DTYPE.itemsize)
        self.assertEqual(C.ARRAY_ELEMENT_SIZES[2], C.NODE_DTYPE.itemsize)
        self.assertEqual(C.ARRAY_ELEMENT_SIZES[4], REPRESENTATION_DTYPE.itemsize)
        self.assertEqual(C.ARRAY_ELEMENT_SIZES[5], C.MATERIAL_RANGE_DTYPE.itemsize)
        self.assertEqual(C.ARRAY_ELEMENT_SIZES[6], C.DECODE_INFO_DTYPE.itemsize)
        # FORMAT 2 moved bricks one slot earlier when the second attribute stream left.
        self.assertEqual(C.ARRAY_ELEMENT_SIZES[9], C.BRICK_DTYPE.itemsize)
        self.assertEqual(C.ARRAY_ELEMENT_SIZES[10], 1)
        self.assertEqual(C.ARRAY_ELEMENT_SIZES[7], 12)
        self.assertEqual(C.ARRAY_ELEMENT_SIZES[3], 4)
        self.assertEqual(C.ARRAY_ELEMENT_SIZES[8], 4)
        self.assertEqual(len(C.ARRAY_ELEMENT_SIZES), len(C.ARRAY_NAMES))

    def test_attribute_stride_formula(self):
        # type: () -> None
        """FORMAT 5 has one record for both kinds: normal, tangent?, colour, uv sets."""
        res = loaded("D")
        header = res.header
        derived = (
            4
            + (4 if header.has_tangents else 0)
            + 4
            + 4 * int(header.num_tex_coords)
        )
        self.assertEqual(header.attribute_stride, derived)
        self.assertEqual(derived, 12)
        for representation in range(facade(res, "representation_count")()):
            rec = rep_rows(res)[representation]
            self.assertEqual(int(rec["attribute_stride"]), 12, str(representation))

    def test_attribute_dtype_shapes(self):
        # type: () -> None
        # FORMAT 5 gives every record the same four lanes: octahedral normal, optional
        # octahedral tangent, RGBA colour, then one 2x16 bit lane per UV set. The colour
        # lane is always there; has_vertex_colors only says whether it carries real data.
        bare = C.attribute_dtype(8, False, False, 0, 16)
        self.assertEqual(list(bare.names), ["normal", "color"])
        self.assertEqual(bare.itemsize, 8)
        self.assertEqual(bare.fields["normal"][0].shape, (2,))
        self.assertEqual(bare.fields["color"][0].shape, (4,))
        plain = C.attribute_dtype(12, False, False, 1, 16)
        self.assertEqual(list(plain.names), ["normal", "color", "uv0"])
        self.assertEqual(plain.itemsize, 12)
        self.assertEqual(
            [plain.fields[name][1] for name in plain.names], [0, 4, 8]
        )
        full = C.attribute_dtype(28, True, True, 4, 16)
        self.assertEqual(
            list(full.names),
            ["normal", "tangent", "color", "uv0", "uv1", "uv2", "uv3"],
        )
        self.assertEqual(full.itemsize, 28)
        self.assertEqual(full.fields["tangent"][0].shape, (3,))
        self.assertEqual(full.fields["color"][0].shape, (4,))
        self.assertEqual(full.fields["uv3"][0].shape, (2,))
        offsets = [full.fields[name][1] for name in full.names]
        self.assertEqual(offsets, [0, 4, 8, 12, 16, 20, 24])
        # The colour lane is not conditional, so the two has_colors arguments cannot
        # change the shape: only tangents and UV sets move the stride.
        self.assertEqual(
            list(C.attribute_dtype(12, False, True, 1, 16).names), list(plain.names)
        )
        self.assertEqual(
            [full.fields[name][1] for name in full.names],
            [C.attribute_dtype(28, True, False, 4, 16).fields[name][1] for name in full.names],
        )
        # A stride that cannot hold the requested fields is refused, not padded. The floor is the
        # normal pair plus the colour quad -- 8 bytes, and only with zero UV sets -- so one set
        # needs 12, and the widest record the header flags can describe (tangent plus four sets)
        # is 28. 24 and 20 below are therefore a record with a UV lane missing, and 8 at one set
        # is the same mistake at the other end.
        with self.assertRaises(AtreeFormatError):
            C.attribute_dtype(24, True, True, 4, 16)
        with self.assertRaises(AtreeFormatError):
            C.attribute_dtype(20, True, True, 4, 16)
        with self.assertRaises(AtreeFormatError):
            C.attribute_dtype(8, False, False, 1, 16)
        with self.assertRaises(AtreeFormatError):
            C.attribute_dtype(12, False, False, 5, 16)
        with self.assertRaises(AtreeFormatError):
            C.attribute_dtype(12, False, False, 1, 8)

    def test_array_spans_tile_the_payload(self):
        # type: () -> None
        for key in FILES:
            res = loaded(key)
            spans = res.header.spans
            self.assertEqual(len(spans), 11)
            cursor = 0
            for span in spans:
                self.assertEqual(span.byte_offset, cursor, span.name)
                self.assertEqual(span.byte_end, cursor + span.byte_size)
                cursor = span.byte_end
            self.assertEqual(cursor, res.payload_size, key)
            self.assertEqual([s.name for s in spans], list(C.ARRAY_NAMES))


@unittest.skipUnless(assets_ready(), "test assets are not present")
class ContainerLoadTest(unittest.TestCase):
    def test_all_assets_load_and_match_their_headers(self):
        # type: () -> None
        for key in FILES:
            res = loaded(key)
            header = res.header
            file_bytes = (ASSETS / FILES[key]).read_bytes()
            self.assertEqual(
                header.compressed,
                file_bytes[C.HEADER_SIZE : C.HEADER_SIZE + 4] == LZ4_FRAME_MAGIC,
            )
            self.assertEqual(res._payload.size, header.payload_size, key)
            self.assertEqual(len(header.counts), len(C.ARRAY_NAMES), key)
            for span in header.spans:
                self.assertEqual(int(span.count), int(header.counts[span.index]), span.name)
            self.assertEqual(len(res.material_names), header.num_materials)
            self.assertEqual(res.nodes.shape[0], int(header.counts[2]), "nodes " + key)
            self.assertEqual(
                rep_rows(res).shape[0], int(header.counts[4]), "representations " + key
            )
            self.assertEqual(res.instances.shape[0], int(header.counts[1]), "instances " + key)
            self.assertEqual(voxel_ids(res).size, int(header.counts[3]))
            self.assertEqual(res.material_ranges.shape[0], int(header.counts[5]))
            self.assertEqual(res.decode_infos.shape[0], int(header.counts[6]))
            self.assertEqual(res.mesh_positions.shape[0], int(header.counts[7]))
            self.assertEqual(res.mesh_indices.size, int(header.counts[8]))
            # FORMAT 2 slot 9 is the brick array and slot 10 the one attribute stream;
            # v4 held mesh_attributes at 9, bricks at 10 and voxel_attributes at 11.
            self.assertEqual(res.bricks.shape[0], int(header.counts[9]))
            self.assertEqual(res.attributes.size, int(header.counts[10]))
            self.assertFalse(hasattr(res, "mesh_attributes"), "v4 stream name is gone")
            self.assertFalse(hasattr(res, "voxel_attributes"), "v4 stream name is gone")

    def test_arrays_are_zero_copy_views_of_the_payload(self):
        # type: () -> None
        res = loaded("D")
        base = int(res._payload.__array_interface__["data"][0])
        for index in (8, 9, 10):
            span = res.header.spans[index]
            name = span.name
            view = getattr(res, name)
            address = int(view.__array_interface__["data"][0])
            self.assertEqual(address, base + span.byte_offset, name)

    def test_measured_truths(self):
        # type: () -> None
        """The shipped tiers against the array table each container carries.

        Every number here is read off the bytes by a struct level walk of the header and
        the array table, which is why it is safe to state it as an expectation while
        ``core.resource`` is mid change. docs/FORMAT.md appendix A is NOT the source for
        this revision, and this case is what notices when it drifts.
        """
        d = loaded("D")
        # instances/nodes: the container's own array table, and the two header count words
        # asserted below. Rows: 3 mesh + 164 voxel = 167.
        self.assertEqual(d.instance_count(), 146)
        self.assertEqual(d.node_count(), 296)
        self.assertEqual(rep_count(d), 167)
        # Header scalars, identical on all four shipped files (FORMAT 2 and appendix A):
        # num_materials 2, num_tex_coords 1, has_tangents 0, has_vertex_colors 0,
        # normal_bits 8, uv_bits 16, num_rays 64, separable 0, voxel_ndf 1,
        # voxel_opacity 0, normal_precision -1, voxel_materials_mask 0x3, flags 1.
        self.assertEqual(d.num_materials, 2)
        self.assertEqual(d.num_tex_coords, 1)
        self.assertFalse(d.has_tangents)
        self.assertFalse(d.has_vertex_colors)
        self.assertEqual(d.format_version, 5)
        self.assertEqual(d.container_version, 2)
        self.assertEqual(d.normal_bits, 8)
        self.assertEqual(d.uv_bits, 16)
        self.assertEqual(d.header.num_rays, 64)
        self.assertEqual(d.voxel_materials_mask, 0x3)
        self.assertEqual(d.header.flags, 1)
        self.assertEqual(d.header.separable, 0)
        self.assertEqual(d.header.voxel_ndf, 1)
        self.assertEqual(d.header.voxel_opacity, 0)
        self.assertEqual(d.header.normal_precision, -1)
        self.assertEqual(d.header.ray_backup, 0.0)
        # payload_size is the decompressed byte count, so it pins the whole array table at
        # once: 11 arrays, 8179312 bytes for D, which is the D row of COUNTS weighted by
        # the v5 element sizes.
        self.assertEqual(d.payload_size, 8179312)
        # One record shape for both kinds, header derived: 4 normal + 0 tangent + 4 colour
        # + 4*1 uv = 12, and the shipped rows all agree with the header.
        self.assertEqual(d.header.attribute_stride, 12)
        a = loaded("A")
        self.assertEqual(a.instance_count(), 1181)
        self.assertEqual(a.node_count(), 2367)
        self.assertEqual(rep_count(a), 1231)
        self.assertEqual(a.payload_size, 71976932)
        self.assertEqual(a.material_names[0], "/Tree_Yoshino_Cherry_01_A/Materials/TwoSided_Material")
        self.assertEqual(a.material_names[1], "/Tree_Yoshino_Cherry_01_A/Materials/Tileable_Material")
        for key, truth in TRUTH.items():
            res = loaded(key)
            self.assertEqual(res.instance_count(), truth["instances"], key)
            self.assertEqual(res.node_count(), truth["nodes"], key)
            self.assertEqual(rep_count(res), truth["representations"], key)
            self.assertEqual(res.payload_size, truth["payload"], key)
            self.assertEqual(
                tuple(int(x) for x in res.header.counts), COUNTS[key], key
            )
            self.assertEqual(
                sum(c * s for c, s in zip(COUNTS[key], C.ARRAY_ELEMENT_SIZES)),
                truth["payload"], key,
            )
            self.assertEqual(res.num_materials, 2, key)
            # The two material names carry the tier letter, so a tier that loads
            # another tier's name blob is visible here rather than in a pixel.
            self.assertEqual(
                [n.rsplit("/", 1)[-1] for n in res.material_names],
                ["TwoSided_Material", "Tileable_Material"],
                key,
            )

@unittest.skipUnless(assets_ready(), "test assets are not present")
class StructureTest(unittest.TestCase):
    def test_leaf_and_internal_fields(self):
        # type: () -> None
        identity = np.eye(4, dtype=np.float32)
        for key in ("D", "C"):
            res = loaded(key)
            invalid = int(C.K_INVALID_INDEX)
            for node in range(res.node_count()):
                rec = res.nodes[node]
                if res.is_leaf(node):
                    self.assertEqual(int(rec["child0"]), invalid)
                    self.assertEqual(int(rec["child1"]), invalid)
                    self.assertNotEqual(int(rec["instance_index"]), invalid)
                    self.assertNotEqual(int(rec[NODE_MESH_FIELD]), invalid)
                    self.assertLess(int(rec["instance_index"]), res.instance_count())
                    self.assertLess(int(rec[NODE_MESH_FIELD]), facade(res, "representation_count")())
                    self.assertEqual(len(res.node_children(node)), 0)
                    self.assertIsNotNone(res.node_instance(node))
                else:
                    self.assertEqual(int(rec["instance_index"]), invalid)
                    self.assertEqual(int(rec[NODE_MESH_FIELD]), invalid)
                    self.assertNotEqual(int(rec["child0"]), invalid)
                    self.assertIsNone(res.node_instance(node))
                    self.assertIsNone(facade(res, "node_mesh_representation")(node))
                    children = res.node_children(node)
                    self.assertIn(len(children), (1, 2))
                    np.testing.assert_array_equal(res.node_transform(node), identity)

    def test_nodes_are_dfs_preorder_with_contiguous_subtrees(self):
        # type: () -> None
        res = loaded("D")
        count = res.node_count()
        for node in range(count):
            for child in res.node_children(node):
                self.assertGreater(child, node, "child of node %d" % node)
        size = np.ones(count, dtype=np.int64)
        for node in range(count - 1, -1, -1):
            for child in res.node_children(node):
                size[node] += size[child]
        self.assertEqual(int(size[0]), count, "the subtree of the root is not everything")
        visited = np.zeros(count, dtype=bool)
        visited[0] = True
        stack = [0]
        while stack:
            node = stack.pop()
            for child in res.node_children(node):
                self.assertLess(child, node + int(size[node]))
                if not visited[child]:
                    visited[child] = True
                    stack.append(child)
        self.assertTrue(bool(visited.all()), "node 0 does not reach every node")

    def test_representations_are_fine_to_coarse_with_mesh_last(self):
        # type: () -> None
        """Format 4 stores a node's voxel span LOD0 first, mesh appended last.

        docs/FORMAT.md 4 says ``voxel_index_count`` is "ordered fine to coarse: LOD0 is
        the finest", and 8.1 states the mesh append is last rather than deriving it from
        the errors; docs/CONTRACT.md 10.79 freezes both for the reader. The v3 build of
        this test asserted the opposite direction, which is the inversion 10.79 records.
        Re-measured over all 2367/1579/1240/296 nodes of the four shipped assets through
        cli/_fallback.py: every span is strictly increasing in lod_error. The retired bake
        was not so clean -- D leaf 4 ended in a real tie (rows 20 and 21 both
        0.008520646952092648), a reading with no live re-deriver -- and that is why the
        assertion is non decreasing and not strictly increasing (decision E, now
        docs/CONTRACT.md 10.82: a tie is legal, a descent is corrupt).
        """
        res = loaded("D")
        labels = []  # type: list
        for node in range(res.node_count()):
            reps = res.representations(node)
            self.assertTrue(reps, "node %d has no representation" % node)
            for rep in reps:
                self.assertIsInstance(rep, RepresentationId)
                self.assertEqual(rep.node, node)
                self.assertIn(rep.kind, ("mesh", "voxel"))
                self.assertTrue(rep.label.isascii(), rep.label)
                self.assertFalse(any(ord(ch) > 127 for ch in rep.label))
                labels.append(rep.label)
            voxel = [rep for rep in reps if rep.kind == "voxel"]
            errors = [float(rep_rows(res)["lod_error"][row_of(rep)]) for rep in voxel]
            self.assertTrue(
                all(a <= b for a, b in zip(errors, errors[1:])),
                "node %d voxel levels are not fine to coarse" % node,
            )
            stored = facade(res, "node_voxel_representations")(node)
            self.assertEqual(
                [row_of(rep) for rep in voxel], stored, "node %d reordered the file" % node
            )
            if res.is_leaf(node):
                self.assertEqual(reps[-1].kind, "mesh", "node %d mesh must be last" % node)
                self.assertEqual(row_of(reps[-1]), facade(res, "node_mesh_representation")(node))
            else:
                self.assertTrue(all(rep.kind == "voxel" for rep in reps))
        self.assertEqual(len(labels), len(set(labels)), "representation labels must be unique")

    def test_voxels_have_error_and_mesh_does_not(self):
        # type: () -> None
        # FORMAT 5 keeps a representation row for every level the splitter was asked for, and a
        # level can collapse to nothing: ``EMPTY_VOXEL_ROWS`` is the census of the rows that did,
        # all of them BVH proxies. An empty voxel row still has a voxel edge -- the reader needs
        # a pitch to describe the emptiness with -- and still has no triangles.
        for key in FILES:
            res = loaded(key)
            empties = set(EMPTY_VOXEL_ROWS.get(key, []))
            measured = set()
            for representation in range(facade(res, "representation_count")()):
                rec = rep_rows(res)[representation]
                if facade(res, "is_voxel_representation")(representation):
                    self.assertGreater(float(rec["lod_error"]), 0.0, key)
                    self.assertEqual(int(rec["num_tris"]), 0, key)
                    self.assertEqual(int(rec["position_offset"]), 0, key)
                    if int(rec["num_bricks"]) == 0:
                        measured.add(representation)
                        # An empty proxy is empty in every column, not in one.
                        self.assertEqual(int(rec["num_voxels"]), 0, key)
                        self.assertEqual(int(rec["num_verts"]), 0, key)
                        self.assertEqual(int(rec["num_material_ranges"]), 0, key)
                        self.assertEqual(
                            res.geometry(representation).vertex_count, 0, key
                        )
                        continue
                    self.assertGreater(int(rec["num_bricks"]), 0, key)
                    self.assertGreaterEqual(int(rec["num_voxels"]), 1, key)
                    self.assertEqual(
                        int(rec["num_voxels"]),
                        int(np.asarray(res.geometry(representation).brick_counts).sum()),
                        "%s voxel row %d counts its bricks and its voxels apart" % (key, representation),
                    )
                else:
                    self.assertEqual(float(rec["lod_error"]), 0.0, key)
                    self.assertGreater(int(rec["num_tris"]), 0, key)
                    self.assertEqual(int(rec["num_bricks"]), 0, key)
                    self.assertGreater(int(rec["num_verts"]), 0, key)
            self.assertEqual(
                measured, empties,
                "%s reads its empty voxel rows as %s, the census says %s"
                % (key, sorted(measured), sorted(empties)),
            )

    def test_brick_masks_and_vertex_offsets(self):
        # type: () -> None
        """FORMAT 5: a brick's vertex_offset is relative to its own representation.

        The v4 record put the row's ``voxel_attribute_offset`` divided by its stride in
        this column, so the first brick of a voxel row named the attribute base of the
        whole stream, and a viewer that treated it as a global index was right. Format 5
        dropped that column's second meaning along with the second attribute stream: the
        first brick of every voxel row is 0, and the global row is
        ``attribute_offset // stride + brick.vertex_offset + rank_in_mask``. Both halves
        are asserted here, on all four tiers rather than on D alone, because the base is
        only visible on a row that is not the first one.
        """
        for key in FILES:
            res = loaded(key)
            stride = int(res.header.attribute_stride)
            rows = rep_rows(res)
            walked = 0
            for representation in range(facade(res, "representation_count")()):
                if not facade(res, "is_voxel_representation")(representation):
                    continue
                rec = rows[representation]
                num_bricks = int(rec["num_bricks"])
                if int(rec["num_voxels"]) == 0:
                    # Format 5 keeps a representation row whose voxelisation collapsed to
                    # nothing: the shipped bake has six on A and two each on B, C and D, all
                    # of them BVH proxy levels at the end of the table. An empty row has to
                    # be empty all the way down, or the first-brick rule below has nothing to
                    # stand on. Its ``brick_offset`` is the write cursor where the row would
                    # have started, which is one past the last real brick, so the bound is
                    # inclusive.
                    self.assertEqual(num_bricks, 0, "%s row %d" % (key, representation))
                    self.assertLessEqual(
                        int(rec["brick_offset"]), res.bricks.shape[0], "%s row %d" % (key, representation)
                    )
                    self.assertEqual(int(rec["num_material_ranges"]), 0, "%s row %d" % (key, representation))
                    self.assertLessEqual(
                        int(rec["first_material_range"]), len(res.material_ranges),
                        "%s row %d points its empty range run past the table" % (key, representation),
                    )
                    self.assertGreater(float(rec["lod_error"]), 0.0, "%s row %d" % (key, representation))
                    continue
                bricks = res.bricks[
                    int(rec["brick_offset"]) : int(rec["brick_offset"]) + num_bricks
                ]
                walked += 1
                self.assertEqual(bricks.shape[0], num_bricks, key)
                mask = D.brick_voxel_mask64(
                    bricks["voxel_mask"][:, 0], bricks["voxel_mask"][:, 1]
                )
                counts = D.brick_voxel_counts(mask)
                self.assertEqual(
                    int(counts.sum()), int(rec["num_voxels"]), "representation_index %d mask popcount" % representation
                )
                base = int(rec["attribute_offset"]) // stride
                offsets = bricks["vertex_offset"].astype(np.int64)
                self.assertEqual(
                    int(offsets[0]), 0,
                    "representation %d first brick vertex_offset is %d, format 5 stores "
                    "it relative to the row's first voxel" % (representation, int(offsets[0])),
                )
                self.assertTrue(bool(np.all(np.diff(offsets) > 0)), "representation %d order" % representation)
                self.assertTrue(bool(np.all(offsets >= 0)), "representation %d lower bound" % representation)
                self.assertTrue(
                    bool(np.all(offsets + counts - 1 < int(rec["num_voxels"]))),
                    "representation %d brick exceeds its own range" % representation,
                )
                self.assertTrue(bool(np.all(counts > 0)), "representation %d has an empty brick" % representation)
                self.assertTrue(bool(np.all(counts <= 64)), "representation %d brick overflows 4x4x4" % representation)
                # The global row the reader must land on, asserted where a wrong base
                # would be visible: a row whose attribute base is not the stream start.
                if base:
                    last = int(offsets[-1]) + int(counts[-1]) - 1
                    self.assertLess(last, int(rec["num_voxels"]), key)
                    self.assertLessEqual(base + last, res.attributes.size // stride - 1, key)
            # Three numbers have to agree: the rows this loop walked with bricks, the rows it
            # skipped because they are empty, and the tier's voxel row count. A loop that fell
            # out early would otherwise look identical to one that finished.
            self.assertEqual(
                walked + len(EMPTY_VOXEL_ROWS[key]),
                TRUTH[key]["representations"] - TRUTH[key]["mesh_rows"],
                "%s brick walk covered %d rows plus %d empty ones" % (key, walked, len(EMPTY_VOXEL_ROWS[key])),
            )

    def test_empty_voxel_rows_are_real_rows_the_reader_answers(self):
        # type: () -> None
        """A voxel level that collapsed to nothing is still addressable, and still on the tree.

        FORMAT 5 writes one representation row per requested level, so a level whose bricks all
        merged away survives as a row with no voxels, no bricks and no material ranges. The
        shipped bake has twelve of them across the four tiers and the root's own coarsest level
        is one of them on every tier -- so an empty row is not an edge case a caller can avoid
        by asking only about leaves, and a reader that divides by ``num_voxels`` or indexes
        ``bricks[0]`` unconditionally dies on the default camera position.
        """
        for key in FILES:
            res = loaded(key)
            rows = rep_rows(res)
            owners = owner_nodes(res)
            empties = [
                index
                for index in range(len(rows))
                if facade(res, "is_voxel_representation")(index)
                and int(rows[index]["num_voxels"]) == 0
            ]
            self.assertEqual(empties, EMPTY_VOXEL_ROWS[key], key)
            root_rows = [index for index in empties if 0 in owners.get(index, ())]
            self.assertEqual(root_rows, [EMPTY_VOXEL_ROWS[key][-1]], key)
            for index in empties:
                self.assertIn(index, owners, "%s empty row %d belongs to no node" % (key, index))
                geo = res.geometry(index)
                self.assertEqual(geo.vertex_count, 0, "%s row %d voxel count" % (key, index))
                self.assertEqual(int(geo.brick_counts.shape[0]), 0, "%s row %d brick count" % (key, index))
                self.assertEqual(int(geo.element_material.size), 0, "%s row %d elements" % (key, index))
                summary = res.representation_summary(index)
                self.assertEqual(summary["voxels"], 0, "%s row %d" % (key, index))
                self.assertEqual(summary["bricks"], 0, "%s row %d" % (key, index))
                self.assertEqual(summary["material_runs"], 0, "%s row %d" % (key, index))
                self.assertEqual(summary["elements"], 0, "%s row %d" % (key, index))
                self.assertGreater(summary["lod_error"], 0.0, "%s row %d" % (key, index))

    def test_representation_spaces(self):
        # type: () -> None
        res = loaded("D")
        # Space is a statement about who references the row, so the CSR recomputed
        # from the node table is the oracle (NAMING 3.3). docs/FORMAT.md 4 gives the
        # field; the same reference sets straight off the bytes are printed by
        # ``py -X utf8 cache/w3_tests/probe.py owners D``.
        owners = owner_nodes(res)
        rows = rep_rows(res)
        self.assertEqual(
            sorted(owners),
            list(range(len(rows))),
            "every representation row must be reachable from the node tree",
        )
        self.assertTrue(
            bool(np.all(index_column(res.hierarchy, "representation_space") >= 0)),
            "no row may be left without a space",
        )
        for row, nodes in owners.items():
            # ``owner_nodes`` maps a row to the node ids that reference it, so leaf
            # ness is a question about the node, asked of the node table (NAMING 3.3).
            kinds = set(bool(res.is_leaf(node)) for node in nodes)
            self.assertEqual(
                len(kinds), 1, "row %d is claimed by leaves and interior nodes" % row
            )
            self.assertEqual(
                facade(res, "representation_space")(row),
                LOCAL_SPACE if kinds.pop() else ASSEMBLY_SPACE,
                "row %d" % row,
            )
        root_rows = facade(res, "node_voxel_representations")(0)
        # The root carries one proxy row and it is the last of the table: measured 166 of
        # 0..166 for D, 836 for B, 638 for C, 1230 for A, i.e. count - 1 in every
        # asset (docs/FORMAT.md 4 says the proxy run is emitted last, bottom-up).
        self.assertEqual(root_rows, [len(rows) - 1])
        self.assertEqual(facade(res, "representation_space")(root_rows[0]), ASSEMBLY_SPACE)
        leaf_count = 0
        for node in range(res.node_count()):
            if not res.is_leaf(node):
                continue
            leaf_count += 1
            mesh = node_mesh_row(res, node)
            self.assertIsNotNone(mesh, "leaf %d" % node)
            self.assertEqual(facade(res, "representation_space")(mesh), LOCAL_SPACE)
            for row in facade(res, "node_voxel_representations")(node):
                self.assertEqual(facade(res, "representation_space")(row), LOCAL_SPACE)
            # The retired half of this test read ``instances["part_index"]``, which the
            # 52 byte record does not ship (docs/FORMAT.md 4: PackedInstance is the three
            # transform rows plus max_scale). What survives is the placement: the leaf's
            # own instance row is reachable from the node table alone, so an instance is
            # never invented for a leaf.
            self.assertGreaterEqual(res.node_instance(node), 0)
            self.assertLess(res.node_instance(node), len(res.instances))
        self.assertEqual(leaf_count, 146)
        with self.assertRaises(AtreeFormatError):
            facade(res, "representation_space")(facade(res, "representation_count")())

    def test_mesh_rows_are_shared_by_leaf_nodes(self):
        # type: () -> None
        """Instancing in v5: one mesh row, many leaves, and the owner is the lowest leaf.

        The boundary refuses the vocabulary the v3 form of this test asked with: ``part``
        and ``parts`` are refusal table entries with no replacement (NAMING B07/B14), the
        instance record carries no source index column, and NAMING 4.4 deletes the lookup
        method outright. NAMING 3.3 replaces the question with three node-table queries,
        so the expected values here are the CSR of the current bake, recomputed from the
        node table alone: asset D's three mesh rows are 0, 6 and 12, referenced by 18, 27
        and 101 leaves (146 in total), owned by nodes 90, 39 and 8, whose instances are 9,
        23 and 118. The leaf side adds 14 shared voxel rows and the 150 interior nodes one
        proxy row each, which together with the 3 mesh rows is the whole 167 row table.
        """
        res = loaded("D")
        rows = rep_rows(res)
        mesh = [i for i in range(len(rows)) if not facade(res, "is_voxel_representation")(i)]
        self.assertEqual(mesh, [0, 6, 12])
        owners = owner_nodes(res)
        by_row = {}  # type: dict
        for node in range(res.node_count()):
            if not res.is_leaf(node):
                continue
            by_row.setdefault(node_mesh_row(res, node), []).append(node)
        self.assertEqual(sorted(by_row), sorted(mesh))
        self.assertEqual(
            [len(by_row[row]) for row in mesh], [18, 27, 101], "leaves per mesh row"
        )
        expected_owner = {0: 90, 6: 39, 12: 8}
        expected_instance = {0: 9, 6: 23, 12: 118}
        for row, nodes in by_row.items():
            first_leaf = min(nodes)
            self.assertEqual(first_leaf, expected_owner[row], "row %d" % row)
            self.assertGreater(len(nodes), 1, "row %d should be shared" % row)
            # NAMING 3.3: "Lowest, not first-seen, so the answer is stable across loads
            # and across a reordered payload", and the owner instance is that node's own
            # instance row. Both are recomputed from the node table, never asked of the
            # viewer's cache.
            self.assertEqual(
                int(index_column(res.hierarchy, "representation_owner_node")[row]),
                first_leaf,
                "row %d" % row,
            )
            if hasattr(res, "representation_owner_node"):
                self.assertEqual(res.representation_owner_node(row), first_leaf, "row %d" % row)
                self.assertEqual(
                    res.representation_owner_instance(row),
                    res.node_instance(first_leaf),
                    "row %d" % row,
                )
            self.assertEqual(res.node_instance(first_leaf), expected_instance[row])
        # Three rows, three distinct owning instances: this is what the retired
        # "a shared mesh representation maps to one source mesh" asserted, restated
        # without the retired grouping word.
        self.assertEqual(
            sorted(expected_instance[r] for r in mesh), [9, 23, 118]
        )
        # The other half of the retired pair of assertions asked whether a voxel row
        # had an owning instance or source index. In v5 the answer is structural:
        # proxies belong to exactly one node each and have no instance, while the leaf
        # voxel rows are the shared LOD bands. Measured on D from the node table:
        # 150 interior rows for 150 interior nodes, 14 leaf rows, no row in both, and
        # no unreferenced row.
        interior_rows, leaf_rows_by_kind = set(), set()
        for row, nodes in owners.items():
            if not facade(res, "is_voxel_representation")(row):
                continue
            # ``owner_nodes`` returns ascending node ids, so the first entry is the lowest
            # node that reaches the row. All owners of a row are the same kind of node
            # (test_representation_spaces asserts exactly that), so the first owner
            # decides whether this is a leaf band or an interior proxy.
            (leaf_rows_by_kind if res.is_leaf(nodes[0]) else interior_rows).add(row)
        self.assertEqual(len(interior_rows), res.node_count() - 146)
        self.assertEqual(len(leaf_rows_by_kind), 14)
        self.assertFalse(interior_rows & leaf_rows_by_kind)
        self.assertEqual(len(interior_rows | leaf_rows_by_kind), len(rows) - len(mesh))
        for row in interior_rows:
            self.assertEqual(len(owners[row]), 1, "interior row %d" % row)
            # ``owner_nodes`` yields node ids, so the single owner is read directly. The
            # proxy row belongs to an interior node, and interior nodes carry no
            # instance of their own (docs/FORMAT.md 4: instances are leaves' placements).
            self.assertIsNone(res.node_instance(min(owners[row])))

    def test_mesh_row_count_is_the_source_mesh_count_not_the_leaf_count(self):
        # type: () -> None
        """Rows and leaves are different numbers on every tier, and the map is not ordered.

        A format that emitted one mesh per leaf would make ``representation_count`` track
        ``leaf count``; format 5 shares one source mesh's row across every leaf that places
        it, so A puts 1181 leaves on 7 mesh rows and C puts 618 on 3. The leaf order does not walk
        the mesh rows either: D's first leaf points at row 12 and a later one at row 0, so
        anything downstream that assumed "row index rises with leaf index" is wrong here.
        """
        for key in FILES:
            res = loaded(key)
            rows = rep_rows(res)
            truth = TRUTH[key]
            leaves = [n for n in range(res.node_count()) if res.is_leaf(n)]
            self.assertEqual(len(leaves), truth["leaves"], key)
            mesh = [i for i in range(len(rows)) if not facade(res, "is_voxel_representation")(i)]
            self.assertEqual(mesh, MESH_ROWS[key], key)
            self.assertEqual(len(mesh), truth["mesh_rows"], key)
            self.assertLess(
                len(mesh), len(leaves),
                "%s has %d mesh rows for %d leaves, so sharing is the whole point"
                % (key, len(mesh), len(leaves)),
            )
            # Every mesh row is actually used, and no leaf is left without one.
            used = set(node_mesh_row(res, n) for n in leaves)
            self.assertEqual(used, set(mesh), key)
            order = [node_mesh_row(res, n) for n in leaves]
            self.assertNotEqual(
                order, sorted(order),
                "%s leaf to mesh row is not monotone, so slot order carries no meaning" % key,
            )
            counts = {}
            for row in order:
                counts[row] = counts.get(row, 0) + 1
            self.assertEqual(sum(counts.values()), len(leaves), key)
            if key in MESH_ROW_LEAVES:
                self.assertEqual(counts, MESH_ROW_LEAVES[key], key)

    def test_material_ranges_cover_elements(self):
        # type: () -> None
        res = loaded("D")
        empties = set(EMPTY_VOXEL_ROWS["D"])
        for representation in range(facade(res, "representation_count")()):
            ids = facade(res, "material_ids_of_representation")(representation)
            rec = rep_rows(res)[representation]
            voxel = facade(res, "is_voxel_representation")(representation)
            expected = (
                int(rec["num_bricks"]) if voxel else int(rec["num_tris"])
            )
            self.assertEqual(ids.dtype, np.dtype("uint32"))
            self.assertEqual(ids.size, expected, "representation %d element ids" % representation)
            self.assertTrue(bool(np.all(ids < res.num_materials)))
            ranges = res._material_ranges_of(representation)
            self.assertEqual(len(ranges), int(rec["num_material_ranges"]))
            if representation in empties or expected == 0:
                # FORMAT 5: a row that collapsed to no elements owns no range either, which is
                # how the six and two empty proxy rows of A and D reach ``num_material_ranges``
                # 0 without leaving a gap in the running table.
                self.assertEqual(
                    len(ranges), 0,
                    "representation %d is empty and still names %d ranges"
                    % (representation, len(ranges)),
                )
                continue
            self.assertGreater(len(ranges), 0, "representation %d has no material range" % representation)
            self.assertEqual(
                int(np.sum(ranges["num_elements"])), expected,
                "representation %d ranges do not cover its %d elements" % (representation, expected),
            )

    def test_material_ids_match_cached_geometry(self):
        # type: () -> None
        res = loaded("D")
        for representation in (0, 1, 5, facade(res, "representation_count")() - 1):
            geo = res.geometry(representation)
            np.testing.assert_array_equal(geo.element_material, facade(res, "material_ids_of_representation")(representation))


@unittest.skipUnless(assets_ready(), "test assets are not present")
class NumericTest(unittest.TestCase):
    def test_mesh_instances_land_inside_resource_bounds(self):
        # type: () -> None
        # Every leaf of every asset is checked, with the instance matrix applied to a
        # slice of the representation's own vertices. Slicing happens before the transform,
        # which is what keeps this affordable: transforming a whole representation once per
        # leaf measured 5.0 s on the 1.9 million triangle asset, more than half the
        # wall clock budget of the whole core suite, for no extra guarantee.
        for key in FILES:
            res = loaded(key)
            lo = res.bounds_min.astype(np.float64)
            hi = res.bounds_max.astype(np.float64)
            slack = 0.02 * np.maximum(hi - lo, 1e-6)
            checked = 0
            for node in range(res.node_count()):
                if not res.is_leaf(node):
                    continue
                mesh = facade(res, "node_mesh_representation")(node)
                if mesh is None:
                    continue
                geo = res.geometry(mesh)
                step = max(1, geo.vertex_count // 2000)
                placed = transform_positions(
                    geo.positions[::step], res.node_transform(node)
                ).astype(np.float64)
                self.assertTrue(bool(np.all(placed >= lo - slack)), "%s node %d low" % (key, node))
                self.assertTrue(bool(np.all(placed <= hi + slack)), "%s node %d high" % (key, node))
                checked += 1
            self.assertGreater(checked, 100)

    def test_normals_are_unit_length(self):
        # type: () -> None
        res = loaded("D")
        worst = 0.0
        checked = 0
        for representation in range(facade(res, "representation_count")()):
            geo = res.geometry(representation)
            self.assertEqual(geo.normals.dtype, np.dtype("float32"))
            self.assertEqual(geo.normals.shape, (geo.vertex_count, 3))
            if geo.vertex_count == 0:
                # An empty BVH proxy row has no vector to normalise; the shape check above is
                # the whole claim, and a reduction over nothing has no maximum.
                continue
            length = np.linalg.norm(geo.normals, axis=1)
            worst = max(worst, float(np.abs(length - 1.0).max()))
            self.assertTrue(
                bool(np.all(np.abs(length - 1.0) <= 1e-3)), "representation %d normals" % representation
            )
            checked += 1
        self.assertGreater(checked, 100, "the tier holds almost nothing to measure")
        self.assertLess(worst, 1e-3)

    def test_uvs_stay_in_the_dequantized_range(self):
        # type: () -> None
        res = loaded("D")
        for representation in range(facade(res, "representation_count")()):
            geo = res.geometry(representation)
            info = res.decode_info(representation)
            self.assertEqual(len(geo.uv_sets), res.num_tex_coords)
            for index, uv in enumerate(geo.uv_sets):
                self.assertEqual(uv.dtype, np.dtype("float32"))
                self.assertEqual(uv.shape, (geo.vertex_count, 2))
                bias = np.asarray(info["uv_bias"][index], dtype=np.float32)
                scale = np.asarray(info["uv_scale"][index], dtype=np.float32)
                low = np.minimum(bias, bias + scale * 65535.0)
                high = np.maximum(bias, bias + scale * 65535.0)
                eps = np.float32(1e-3) * np.maximum(np.abs(high), np.float32(1.0))
                self.assertTrue(bool(np.all(uv >= low - eps)), "representation %d uv low" % representation)
                self.assertTrue(bool(np.all(uv <= high + eps)), "representation %d uv high" % representation)

    def test_colors_are_a_lane_in_every_record_and_a_field_only_when_real(self):
        # type: () -> None
        """FORMAT 5: the RGBA lane is in every record, the colour channel only where it is data.

        The v4 mesh record was normal plus UV only, so a mesh geometry had no colour to report
        and this case asserted ``colors is None`` for it. Format 5 merged the two streams into
        one shape, so the colour lane is in a mesh row's record like any other -- that is a
        statement about :func:`container.attribute_dtype`, which names ``color`` whatever the
        header says. What the geometry reports is the other half: ``core/resource.py`` decodes
        a mesh row with ``has_vertex_colors`` and a voxel row with ``True``, because the builder
        forces the colour on the voxel representation and derives the header flag from the mesh
        surfaces alone (``Representation.cpp:151``). On the shipped tiers the flag is 0, so a
        mesh ``Geometry`` carries no colour channel and a voxel one carries its baked shading
        and NDF alpha. Tangents stay conditional on their own header flag, which the shipped
        assets clear at 0.
        """
        res = loaded("D")
        count = facade(res, "representation_count")()
        voxels = [c for c in range(count) if facade(res, "is_voxel_representation")(c)]
        meshes = [c for c in range(count) if c not in set(voxels)]
        self.assertTrue(voxels and meshes)
        self.assertFalse(res.has_vertex_colors, "the shipped tiers carry no real mesh colours")
        # One record layout for the whole stream, and it names the lane for both kinds.
        lanes = C.attribute_dtype(
            res.header.attribute_stride, res.has_tangents, False,
            res.num_tex_coords, res.uv_bits,
        )
        self.assertIn("color", list(lanes.names))
        self.assertEqual(lanes.fields["color"][0].shape, (4,))
        for representation in range(count):
            geo = res.geometry(representation)
            voxel = facade(res, "is_voxel_representation")(representation)
            self.assertIsNone(geo.tangents, "representation %d has no tangents" % representation)
            if not voxel:
                # The flag says the mesh lane holds the white the builder substituted for a
                # source without colours, so the reader withholds the channel rather than
                # hand a renderer a tint made of nothing.
                self.assertIsNone(
                    geo.colors,
                    "mesh representation %d reports a colour channel while the header says "
                    "has_vertex_colors is 0" % representation,
                )
                self.assertFalse(geo.to_info()["has_colors"], str(representation))
                continue
            self.assertIsNotNone(
                geo.colors,
                "representation %d has no colour field: a voxel's RGBA lane carries the "
                "ray-baked shading and the NDF alpha regardless of the header flag"
                % representation,
            )
            self.assertEqual(geo.colors.dtype, np.dtype("float32"), str(representation))
            self.assertEqual(geo.colors.shape, (geo.vertex_count, 4), str(representation))
            self.assertTrue(bool(np.all(geo.colors >= 0.0)), str(representation))
            self.assertTrue(bool(np.all(geo.colors <= 1.0)), str(representation))
            self.assertTrue(geo.to_info()["has_colors"], str(representation))
            if geo.vertex_count == 0:
                continue
            # A voxel record shares the mesh lane layout, so the colour is white too, but the
            # builder overwrites alpha with the NDF anisotropy when voxel_ndf is set -- which it
            # is on every shipped tier. Reading alpha as opacity here would make the tree fade
            # out, so the split is asserted rather than the whole vector.
            np.testing.assert_array_equal(
                geo.colors[:, :3], np.ones((geo.vertex_count, 3), dtype=np.float32),
                err_msg="voxel representation %d is not the white default" % representation,
            )
            if representation in SINGLE_VOXEL_ROWS["D"]:
                continue
            self.assertGreater(
                len(np.unique(np.round(geo.colors[:, 3], 6))), 1,
                "voxel representation %d alpha lane is flat: the shipped bake carries a real "
                "anisotropy per voxel (voxel_ndf 1), so the alpha lane is not the colour alpha"
                % representation,
            )

    def test_geometry_fields_are_consistent(self):
        # type: () -> None
        res = loaded("D")
        geo = res.geometry(0)
        self.assertIsInstance(geo, Geometry)
        self.assertEqual(geo.kind, "mesh")
        self.assertEqual(row_of(geo), 0)
        self.assertEqual(geo.space, LOCAL_SPACE)
        self.assertEqual(geo.lod_error, 0.0)
        self.assertEqual(geo.voxel_size, 0.0)
        self.assertEqual(geo.indices.dtype, np.dtype("uint32"))
        self.assertEqual(geo.indices.size % 3, 0)
        self.assertLess(int(geo.indices.max()), geo.vertex_count)
        self.assertEqual(geo.tangents, None)
        np.testing.assert_allclose(geo.bounds[0], geo.positions.min(axis=0), rtol=1e-5)
        np.testing.assert_allclose(geo.bounds[1], geo.positions.max(axis=0), rtol=1e-5)
        self.assertEqual(geo.bounds.dtype, np.dtype("float32"))
        self.assertEqual(geo.bounds.shape, (2, 3))
        self.assertEqual(geo.to_info()["vertices"], geo.vertex_count)

        voxel_representation = next(c for c in range(facade(res, "representation_count")()) if facade(res, "is_voxel_representation")(c))
        vgeo = res.geometry(voxel_representation)
        self.assertEqual(vgeo.kind, "voxel")
        self.assertEqual(vgeo.indices.size, 0)
        self.assertEqual(vgeo.voxel_size, vgeo.lod_error)
        self.assertGreater(vgeo.voxel_size, 0.0)
        self.assertEqual(int(rep_rows(res)["num_voxels"][voxel_representation]), vgeo.vertex_count)
        self.assertEqual(vgeo.element_material.size, int(rep_rows(res)["num_bricks"][voxel_representation]))

    def test_geometry_cache_returns_the_same_object(self):
        # type: () -> None
        res = loaded("D")
        first = res.geometry(3)
        self.assertIs(res.geometry(3), first)
        self.assertIs(res.geometry(3), first)
        res.clear_geometry_cache()
        second = res.geometry(3)
        self.assertIsNot(second, first)
        np.testing.assert_array_equal(second.positions, first.positions)
        np.testing.assert_array_equal(second.normals, first.normals)

    def test_voxel_centers_follow_the_brick_formula(self):
        # type: () -> None
        res = loaded("D")
        representation_index = next(c for c in range(facade(res, "representation_count")()) if facade(res, "is_voxel_representation")(c))
        rec = rep_rows(res)[representation_index]
        geo = res.geometry(representation_index)
        bricks = res.bricks[
            int(rec["brick_offset"]) : int(rec["brick_offset"]) + int(rec["num_bricks"])
        ]
        origin, _block_max, offsets = D.unpack_brick(
            bricks["voxel_mask"][:, 0],
            bricks["voxel_mask"][:, 1],
            bricks["position_and_max"][:, 0],
            bricks["position_and_max"][:, 1],
        )
        counts = D.brick_voxel_counts(
            D.brick_voxel_mask64(bricks["voxel_mask"][:, 0], bricks["voxel_mask"][:, 1])
        )
        stride = int(rec["attribute_stride"])
        base = int(rec["attribute_offset"]) // stride
        lod = float(rec["lod_error"])
        first_brick = int(counts[0])
        manual = (origin[0].astype(np.float32) + offsets[:first_brick].astype(np.float32) + 0.5) * np.float32(lod)
        # The offset is relative to the row's first voxel, so it indexes the geometry
        # directly; v4 had to subtract the row's attribute base here.
        start = int(bricks["vertex_offset"][0])
        self.assertEqual(start, 0, "representation %d first brick" % representation_index)
        np.testing.assert_allclose(geo.positions[start : start + first_brick], manual, rtol=1e-5, atol=1e-6)

    def test_transformed_positions_apply_the_instance_matrix(self):
        # type: () -> None
        res = loaded("D")
        node = next(n for n in range(res.node_count()) if res.is_leaf(n))
        mesh = facade(res, "node_mesh_representation")(node)
        matrix = res.node_transform(node).astype(np.float64)
        local = res.geometry(mesh).positions.astype(np.float64)
        sample = local[:: max(1, local.shape[0] // 400)]
        homo = np.hstack([sample, np.ones((sample.shape[0], 1))])
        expected = (homo @ matrix.T)[:, :3]
        got = res.transformed_positions(node, mesh).astype(np.float64)[:: max(1, local.shape[0] // 400)]
        np.testing.assert_allclose(got, expected, rtol=1e-4, atol=1e-5)


@unittest.skipUnless(assets_ready(), "test assets are not present")
class DecodeUnitTest(unittest.TestCase):
    def test_octahedron_known_vectors(self):
        # type: () -> None
        x = [0, 255, 128, 128, 0, 128]
        y = [128, 128, 0, 255, 0, 128]
        decoded = D.octahedron_decode_xy(x, y, 8)
        expected = [
            [-1.0, 0.0, 0.0],
            [1.0, 0.0, 0.0],
            [0.0, -1.0, 0.0],
            [0.0, 1.0, 0.0],
            [0.0, 0.0, -1.0],
            [0.0, 0.0, 1.0],
        ]
        self.assertEqual(decoded.dtype, np.dtype("float32"))
        self.assertEqual(decoded.shape, (6, 3))
        np.testing.assert_allclose(decoded, expected, atol=1e-2)
        length = np.linalg.norm(decoded, axis=1)
        np.testing.assert_allclose(length, np.ones(6), atol=1e-6)

    def test_octahedron_scalar_and_shapes(self):
        # type: () -> None
        single = D.octahedron_decode_xy(0, 0, 8)
        self.assertEqual(single.shape, (1, 3))
        np.testing.assert_allclose(single[0], [0.0, 0.0, -1.0], atol=1e-6)
        grid = np.zeros((4, 4), dtype=np.uint8)
        out = D.octahedron_decode_xy(grid, grid, 8)
        self.assertEqual(out.shape, (4, 4, 3))
        with self.assertRaises(AtreeFormatError):
            D.octahedron_decode_xy([0, 1], [0], 8)
        with self.assertRaises(AtreeFormatError):
            D.octahedron_decode_xy([0], [0], 0)

    def test_bitreverse32_matches_scalar_reference(self):
        # type: () -> None
        def reference(value):
            out = 0
            for bit in range(32):
                if value & (1 << bit):
                    out |= 1 << (31 - bit)
            return out

        values = [0, 1, 2, 0x80000000, 0xDEADBEEF, 0x12345678, 0xFFFFFFFF, 0x00FF00FF]
        got = D.bitreverse32(np.array(values, dtype=np.uint32))
        self.assertEqual([int(v) for v in got], [reference(v) for v in values])
        self.assertEqual(D.bitreverse32(0x12345678).dtype, np.dtype("uint32"))

    def test_brick_voxel_mask64_and_counts(self):
        # type: () -> None
        # mask0 reversed must be the high half, mask1 reversed the low half.
        def reference(value):
            out = 0
            for bit in range(32):
                if value & (1 << bit):
                    out |= 1 << (31 - bit)
            return out

        mask64 = (np.uint64(reference(0x00000001)) << np.uint64(32)) | np.uint64(
            reference(0x80000000)
        )
        got = D.brick_voxel_mask64([0x00000001], [0x80000000])
        self.assertEqual(int(got[0]), int(mask64))
        self.assertEqual(int(D.brick_voxel_counts(got)[0]), 2)
        grid = D.unpack_brick_mask([0x00000001], [0x80000000])
        self.assertEqual(grid.shape, (1, 64))
        self.assertTrue(bool(grid[0][0]), "mask1 reversed puts bit 0 at index 0")
        self.assertTrue(bool(grid[0][63]), "mask0 reversed is the high half")
        self.assertEqual(int(np.count_nonzero(grid)), 2)

    def test_brick_voxels_order(self):
        # type: () -> None
        mask = (np.uint64(1) << np.uint64(0)) | (np.uint64(1) << np.uint64(5))
        offsets, brick_index, counts = D.brick_voxels(mask)
        np.testing.assert_array_equal(offsets, [[0, 0, 0], [1, 1, 0]])
        np.testing.assert_array_equal(brick_index, [0, 0])
        self.assertEqual(int(counts[0]), 2)
        two = np.array([mask, np.uint64(0)], dtype=np.uint64)
        offsets, brick_index, counts = D.brick_voxels(two)
        np.testing.assert_array_equal(counts, [2, 0])
        np.testing.assert_array_equal(brick_index, [0, 0])
        self.assertEqual(offsets.shape, (2, 3))

    def test_tangent_sign_flag(self):
        # type: () -> None
        packed = np.array([[128, 128, 0xFF], [128, 128, 0x00], [128, 128, 0x7F]], dtype=np.uint8)
        tangents = D.decode_tangents(packed, 8)
        self.assertEqual(tangents.shape, (3, 4))
        self.assertEqual(tangents.dtype, np.dtype("float32"))
        np.testing.assert_allclose(tangents[:, 3], [1.0, -1.0, -1.0])
        np.testing.assert_allclose(tangents[0, :3], [0.0, 0.0, 1.0], atol=1e-2)
        with self.assertRaises(AtreeFormatError):
            D.decode_tangents(np.zeros((2, 2), dtype=np.uint8), 8)

    def test_rgba8_conversion(self):
        # type: () -> None
        out = D.rgba8_to_float32(np.array([[0, 85, 170, 255]], dtype=np.uint8))
        self.assertEqual(out.dtype, np.dtype("float32"))
        np.testing.assert_allclose(out[0], [0.0, 85 / 255.0, 170 / 255.0, 1.0], rtol=1e-6)
        with self.assertRaises(AtreeFormatError):
            D.rgba8_to_float32(np.zeros((1, 3), dtype=np.uint8))

    def test_uv_dequantize_and_range(self):
        # type: () -> None
        uv = D.dequantize_uvs(
            np.array([[0, 65535]], dtype=np.uint16),
            np.array([2.0, 1.0], dtype=np.float32),
            np.array([-1.0, 0.25], dtype=np.float32),
        )
        np.testing.assert_allclose(uv[0], [-1.0, 0.25 + 65535.0], rtol=1e-4)
        low, high = D.decode_uv_range([0.5, 1.0], [0.25, 0.0], 16)
        np.testing.assert_allclose(low, [0.25, 0.0])
        np.testing.assert_allclose(high, [0.25 + 0.5 * 65535.0, 65535.0], rtol=1e-4)

    def test_element_material_expansion(self):
        # type: () -> None
        ranges = np.array(
            [(0, 3, 1), (3, 2, 0)],
            dtype=[("first_element", "u4"), ("num_elements", "u4"), ("material_index", "u4")],
        )
        out = D.element_material_from_ranges(ranges, 5)
        np.testing.assert_array_equal(out, [1, 1, 1, 0, 0])
        np.testing.assert_array_equal(D.element_material_from_ranges(ranges[:0], 4), [0, 0, 0, 0])
        gap = np.array(
            [(0, 1, 0), (2, 1, 1)],
            dtype=ranges.dtype,
        )
        with self.assertRaises(AtreeFormatError):
            D.element_material_from_ranges(gap, 3)
        short = np.array([(0, 2, 0)], dtype=ranges.dtype)
        with self.assertRaises(AtreeFormatError):
            D.element_material_from_ranges(short, 3)

    def test_decode_attributes_handles_empty_records(self):
        # type: () -> None
        # FORMAT 5's narrowest record is 12 bytes: the octahedral normal, the always present
        # RGBA lane and one UV pair. A zero length view of it is what an empty representation
        # hands the decoder, so the call has to answer with empty channels rather than fail
        # on a reduction over nothing.
        dtype = C.attribute_dtype(12, False, False, 1, 16)
        empty = np.zeros(0, dtype=dtype)
        scale = np.zeros((4, 2), dtype=np.float32)
        bias = np.zeros((4, 2), dtype=np.float32)
        normals, tangents, colors, uv_sets = D.decode_attributes(
            empty, scale, bias, 1, False, False, 8
        )
        self.assertEqual(normals.shape, (0, 3))
        self.assertIsNone(tangents)
        self.assertIsNone(colors)
        self.assertEqual(len(uv_sets), 1)
        self.assertEqual(uv_sets[0].shape, (0, 2))
        # A voxel row of an asset that left ``has_vertex_colors`` off still decodes its lane,
        # because the caller asks for it explicitly (``core/resource.py`` passes True for a
        # voxel); the empty case has to stay empty rather than grow a row.
        _n, _t, colors, uv_sets = D.decode_attributes(
            empty, scale, bias, 1, False, True, 8
        )
        self.assertEqual(colors.shape, (0, 4))
        self.assertEqual(uv_sets[0].shape, (0, 2))
        wide = C.attribute_dtype(28, True, False, 4, 16)
        _n, tangents, _c, uv_sets = D.decode_attributes(
            np.zeros(0, dtype=wide), scale, bias, 4, True, False, 8
        )
        self.assertEqual(tangents.shape, (0, 4))
        self.assertEqual([uv.shape for uv in uv_sets], [(0, 2)] * 4)


@unittest.skipUnless(assets_ready(), "test assets are not present")
class BrickRoundTripTest(unittest.TestCase):
    """Fixed point checks against the shifts that packBrick writes in C++."""

    POS_MASK = (1 << 19) - 1

    @staticmethod
    def reverse32(value):
        # type: (int) -> int
        out = 0
        for bit in range(32):
            if value & (1 << bit):
                out |= 1 << (31 - bit)
        return out

    def cpp_pack(self, origin, block_max, mask64, vertex_offset):
        # type: (tuple, tuple, int, int) -> tuple
        """The literal bit layout from Encode/AssemblyTreeEncode.cpp packBrick."""
        xu = origin[0] & self.POS_MASK
        yu = origin[1] & self.POS_MASK
        zu = origin[2] & self.POS_MASK
        low = (
            (block_max[0] - 1)
            | ((block_max[1] - 1) << 2)
            | ((block_max[2] - 1) << 4)
            | ((xu << 6) & 0xFFFFFFFF)
            | ((yu << 25) & 0xFFFFFFFF)
        ) & 0xFFFFFFFF
        high = (((yu >> 7) & self.POS_MASK) | ((zu << 12) & 0xFFFFFFFF)) & 0xFFFFFFFF
        mask0 = self.reverse32((mask64 >> 32) & 0xFFFFFFFF)
        mask1 = self.reverse32(mask64 & 0xFFFFFFFF)
        return (mask0, mask1, low, high, vertex_offset)

    def test_synthetic_round_trip(self):
        # type: () -> None
        # Brick origins are 19 bit signed, so every component must stay inside
        # -262144..262143 or the stored bits cannot represent it.
        cases = [
            ((0, 0, 0), (1, 1, 1), 1),
            ((-3, 262143, -1), (4, 2, 3), (1 << 63) | (1 << 0) | (1 << 21)),
            ((-262144, 262143, -131072), (3, 4, 1), (1 << 5) | (1 << 42) | (1 << 63)),
            ((7, -8, 9), (2, 2, 2), (1 << 63) | (1 << 31) | (1 << 30) | (1 << 0)),
        ]
        for origin, block_max, mask64 in cases:
            packed = self.cpp_pack(origin, block_max, mask64, 77)
            got_origin, got_max, got_offsets = D.unpack_brick(*packed[:4])
            np.testing.assert_array_equal(got_origin, np.array(origin, dtype=np.int32))
            np.testing.assert_array_equal(got_max, np.array(block_max, dtype=np.int32))
            bits = [bit for bit in range(64) if (mask64 >> bit) & 1]
            expected = np.array(
                [[bit & 3, (bit >> 2) & 3, (bit >> 4) & 3] for bit in bits], dtype=np.uint8
            )
            np.testing.assert_array_equal(got_offsets, expected)
            # Decoding then re-packing must give the original four words back.
            repacked = self.cpp_pack(
                tuple(int(v) for v in got_origin),
                tuple(int(v) for v in got_max),
                mask64,
                77,
            )
            self.assertEqual(repacked, packed)

    def test_batch_matches_scalar(self):
        # type: () -> None
        origins = [(-1, 2, 3), (0, 0, 0), (123456, -130033, 7)]
        block_maxes = [(1, 2, 3), (4, 4, 4), (2, 1, 4)]
        masks = [(1 << 0), (1 << 63) | (1 << 40), (1 << 3) | (1 << 17) | (1 << 55)]
        packed = [
            self.cpp_pack(o, b, m, i)
            for i, (o, b, m) in enumerate(zip(origins, block_maxes, masks))
        ]
        m0 = np.array([p[0] for p in packed], dtype=np.uint32)
        m1 = np.array([p[1] for p in packed], dtype=np.uint32)
        p0 = np.array([p[2] for p in packed], dtype=np.uint32)
        p1 = np.array([p[3] for p in packed], dtype=np.uint32)
        origin, block_max, offsets = D.unpack_brick(m0, m1, p0, p1)
        self.assertEqual(origin.shape, (3, 3))
        self.assertEqual(block_max.shape, (3, 3))
        expected_rows = []  # type: list
        for index, single in enumerate(packed):
            one_origin, one_max, one_offsets = D.unpack_brick(*single[:4])
            np.testing.assert_array_equal(origin[index], one_origin)
            np.testing.assert_array_equal(block_max[index], one_max)
            expected_rows.append(one_offsets)
        np.testing.assert_array_equal(offsets, np.concatenate(expected_rows, axis=0))

    def test_real_bricks_match_hand_computation(self):
        # type: () -> None
        res = loaded("D")
        stride = int(res.header.attribute_stride)
        picks = [c for c in range(facade(res, "representation_count")()) if facade(res, "is_voxel_representation")(c)][:3]
        self.assertEqual(len(picks), 3)
        checked = 0
        for representation in picks:
            rec = rep_rows(res)[representation]
            bricks = res.bricks[
                int(rec["brick_offset"]) : int(rec["brick_offset"]) + int(rec["num_bricks"])
            ]
            lod = float(rec["lod_error"])
            positions = res.geometry(representation).positions
            for local in (0, bricks.shape[0] // 2, int(bricks.shape[0]) - 1):
                brick = bricks[local]
                m0 = int(brick["voxel_mask"][0])
                m1 = int(brick["voxel_mask"][1])
                pm0 = int(brick["position_and_max"][0])
                pm1 = int(brick["position_and_max"][1])
                origin, block_max, offsets = D.unpack_brick(m0, m1, pm0, pm1)

                self.assertEqual(int(block_max[0]), (pm0 & 3) + 1)
                self.assertEqual(int(block_max[1]), ((pm0 >> 2) & 3) + 1)
                self.assertEqual(int(block_max[2]), ((pm0 >> 4) & 3) + 1)

                x = (pm0 >> 6) & self.POS_MASK
                y = ((pm0 >> 25) | ((pm1 << 7) & 0xFFFFFFFF)) & self.POS_MASK
                z = (pm1 >> 12) & self.POS_MASK

                def sign(value):
                    # type: (int) -> int
                    return value - (1 << 19) if value & (1 << 18) else value

                hand_origin = np.array([sign(x), sign(y), sign(z)], dtype=np.int32)
                np.testing.assert_array_equal(origin, hand_origin)

                mask64 = (self.reverse32(m0) << 32) | self.reverse32(m1)
                bits = [bit for bit in range(64) if (mask64 >> bit) & 1]
                hand_offsets = np.array(
                    [[bit & 3, (bit >> 2) & 3, (bit >> 4) & 3] for bit in bits], dtype=np.uint8
                )
                np.testing.assert_array_equal(offsets, hand_offsets)

                center = np.array(
                    [
                        (int(hand_origin[0]) + int(hand_offsets[0][0]) + 0.5) * lod,
                        (int(hand_origin[1]) + int(hand_offsets[0][1]) + 0.5) * lod,
                        (int(hand_origin[2]) + int(hand_offsets[0][2]) + 0.5) * lod,
                    ],
                    dtype=np.float32,
                )
                index = int(brick["vertex_offset"])
                np.testing.assert_allclose(
                    positions[index], center, rtol=1e-5, atol=1e-6,
                    err_msg="representation %d brick %d" % (representation, local),
                )
                # Re-packing the decoded brick must reproduce the stored words.
                again = self.cpp_pack(
                    (int(origin[0]), int(origin[1]), int(origin[2])),
                    (int(block_max[0]), int(block_max[1]), int(block_max[2])),
                    mask64,
                    int(brick["vertex_offset"]),
                )
                self.assertEqual(again[:4], (m0, m1, pm0, pm1))
                checked += 1
        self.assertEqual(checked, 9)


@unittest.skipUnless(assets_ready(), "test assets are not present")
class PerformanceTest(unittest.TestCase):
    def test_a_all_mesh_decode_budget(self):
        # type: () -> None
        res = fresh("A")
        mesh = [c for c in range(facade(res, "representation_count")()) if not facade(res, "is_voxel_representation")(c)]
        tris = int(rep_rows(res)["num_tris"][mesh].astype(np.int64).sum())
        self.assertGreater(tris, 1900000, "A should carry about 1.9 M mesh triangles")
        start = time.perf_counter()
        verts = 0
        for representation in mesh:
            verts += res.geometry(representation).vertex_count
        elapsed = time.perf_counter() - start
        _record("A geometry: %d mesh representations, %d tris" % (len(mesh), tris), elapsed)
        # Every mesh representation slices the shared position array, so the summed
        # vertex count cannot be smaller than the array it reads from.
        self.assertGreaterEqual(verts, int(res.mesh_positions.shape[0]))
        self.assertEqual(verts, int(rep_rows(res)["num_verts"][mesh].astype(np.int64).sum()))
        self.assertLess(elapsed, 4.0, "A mesh geometry decode exceeded 4 s: %.3f s" % elapsed)



class RepresentationApiTest(unittest.TestCase):
    """The RepresentationId shape consumers are allowed to depend on.

    The contract freezes this to attribute access on purpose: a renderer or a CLI
    that unpacks the record positionally breaks the moment a field is appended.
    """

    def test_field_order_defaults_and_positional_compatibility(self):
        # type: () -> None
        plain = RepresentationId(3, 7, "voxel", "node 3 voxel LOD 0 (0.5000)")
        self.assertEqual(plain.node, 3)
        self.assertEqual(row_of(plain), 7)
        self.assertEqual(plain.kind, "voxel")
        self.assertEqual(plain.label, "node 3 voxel LOD 0 (0.5000)")
        self.assertEqual(plain.lod_error, 0.0)
        self.assertTrue(plain.is_voxel)
        filled = RepresentationId(3, 7, "mesh", "label", 0.25)
        self.assertEqual(filled.lod_error, 0.25)
        self.assertFalse(filled.is_voxel)
        self.assertEqual(
            filled, pick_args(3, 7, "mesh", "label", 0.25)
        )

    def test_stays_a_record_not_a_sequence(self):
        # type: () -> None
        rep = RepresentationId(1, 2, "mesh", "label", 0.0)
        self.assertFalse(hasattr(rep, "__iter__"))
        with self.assertRaises(TypeError):
            list(rep)
        with self.assertRaises(TypeError):
            node, representation_index, kind, label, error = rep
        with self.assertRaises(Exception):
            rep.node = 9
        self.assertEqual(len({rep, RepresentationId(1, 2, "mesh", "label", 0.0)}), 1)

    def test_representation_dict_is_the_shared_serialisation(self):
        # type: () -> None
        rep = RepresentationId(1, 2, "voxel", "l", 0.5)
        data = representation_dict(rep)
        self.assertEqual(set(data), REPRESENTATION_KEYS)
        self.assertIs(type(data["node"]), int)
        self.assertIs(type(data["lod_error"]), float)
        self.assertIs(type(data["is_voxel"]), bool)
        self.assertEqual(json.loads(json.dumps(data))["label"], "l")
        self.assertIsNone(representation_dict(None))


@unittest.skipUnless(assets_ready(), "test assets are not present")
class DefaultRepresentationTest(unittest.TestCase):
    """The one place the viewer decides what a node shows first."""

    def test_rule_over_every_node_of_the_shipped_assets(self):
        # type: () -> None
        """The format 4 band rule, over every node of all four shipped tiers.

        Ruling (docs/CONTRACT.md 10.79 and 10.80, with 10.82 keeping the tie leg legal):
        ``representations(node)`` is the node's stored order with LOD 0 the finest
        level, and the default is the coarsest member, ties broken towards the
        smallest LOD index. Both ends are therefore computed from the values here,
        independently of the viewer, and the order claim is stated separately below
        as the ladder shape, because the ladder shape is the thing format 4 changed
        and format 3 had backwards.

        Derivation of the expectation: PackedNode::voxelIndexOffset/Count address one
        run of the flat representation id array (docs/FORMAT.md 4), and the builder
        writes that run non decreasing in PackedCluster::lod_error, which is the voxel
        size. Re-measured straight off the bytes of the four shipped files with
        cli/_fallback.py: 1181/787/618/146 multi level chains, 0 of them decreasing and
        0 of them tied anywhere, so every ladder on disk today ascends strictly. The
        416/318/264/27 chains tied at the coarse end were a reading of the retired
        format 4 bake taken with its own probe, and that probe has no live re-deriver;
        the gate stays non decreasing either way because 10.82 keeps a tie legal.
        """
        for key in FILES:
            res = loaded(key)
            for node in range(res.node_count()):
                reps = res.representations(node)
                chosen = res.default_representation(node)
                self.assertIsNotNone(chosen, "%s node %d has no representation" % (key, node))
                self.assertIn(chosen, reps, "%s node %d default is not one of its reps" % (key, node))
                voxels = [rep for rep in reps if rep.kind == "voxel"]
                errors = [rep.lod_error for rep in voxels]
                # Decision C/E: the published list is the stored order, LOD 0 first,
                # so the errors along it never decrease. Ties are legal, a decrease is
                # a corrupt ladder.
                self.assertEqual(
                    errors, sorted(errors), "%s node %d LOD ladder is not fine to coarse" % (key, node)
                )
                if not res.is_leaf(node):
                    self.assertEqual(
                        row_of(chosen), row_of(_coarsest(voxels)), "%s node %d" % (key, node)
                    )
                    self.assertEqual(chosen.lod_error, max(errors))
                elif node_mesh_row(res, node) is not None:
                    self.assertEqual(chosen.kind, "mesh", "%s node %d" % (key, node))
                    self.assertEqual(row_of(chosen), node_mesh_row(res, node))
                    self.assertEqual(chosen.lod_error, 0.0)
                else:
                    self.assertEqual(
                        row_of(chosen), row_of(_finest(voxels)), "%s node %d" % (key, node)
                    )
                    self.assertEqual(chosen.lod_error, min(errors))

    def test_every_leaf_of_a_shipped_asset_owns_a_mesh_row(self):
        # type: () -> None
        """Why the meshless branch above is never taken on the shipped tiers.

        Measured off the array table and the node table of the current bake: the leaf count
        and the number of leaves naming a mesh representation agree on every tier
        (1181/1181, 787/787, 618/618, 146/146), and the mesh rows themselves are 7/7/3/3,
        because the tiers share their source meshes.

        The mesh row ids are not 0, 1, 2 ... : format 5 lays the representation table out
        one block per source mesh, the mesh row first and then the shared voxel ladder that
        belongs to it (docs/FORMAT.md 3), so A and B answer 0, 8, 15, 22, 28, 34, 40 and
        C and D answer 0, 6, 12. The gaps are the ladders: each part carries 7, 6, 7, 6, 6,
        6 and 5 voxel rows on A before the next mesh row opens. What the format actually
        promises is weaker and stronger at once: the leaves reach every mesh row of the
        table exactly once each, in table order. Stating it as its own case means the
        branch rule above fails loudly if a future bake ever ships a leaf without a mesh,
        instead of the else branch quietly becoming reachable with no coverage.
        """
        mesh_rows = {"A": 7, "B": 7, "C": 3, "D": 3}
        mesh_row_ids = MESH_ROWS
        for key in FILES:
            res = loaded(key)
            leaves = [n for n in range(res.node_count()) if res.is_leaf(n)]
            self.assertEqual(len(leaves), res.instance_count(), key)
            owners = set()
            for node in leaves:
                mesh = node_mesh_row(res, node)
                self.assertIsNotNone(mesh, "%s leaf %d has no mesh row" % (key, node))
                owners.add(mesh)
            declared = [row for row in range(rep_count(res))
                        if not facade(res, "is_voxel_representation")(row)]
            self.assertEqual(sorted(owners), declared, key)
            self.assertEqual(declared, mesh_row_ids[key], key)
            self.assertEqual(len(owners), mesh_rows[key], key)

    def test_out_of_range_nodes_are_refused(self):
        # type: () -> None
        res = loaded("D")
        for node in (-1, res.node_count(), res.node_count() + 25):
            with self.assertRaises(AtreeFormatError):
                res.default_representation(node)
            with self.assertRaises(AtreeFormatError):
                res.node_summary(node)

    def test_lod_error_of_every_representation_matches_its_representation(self):
        # type: () -> None
        res = loaded("D")
        for node in range(res.node_count()):
            for rep in res.representations(node):
                stored = float(rep_rows(res)["lod_error"][row_of(rep)])
                if rep.kind == "voxel":
                    self.assertEqual(rep.lod_error, stored, rep.label)
                    self.assertIn("%.4f" % stored, rep.label)
                else:
                    self.assertEqual(rep.lod_error, 0.0, rep.label)
                    self.assertEqual(stored, 0.0, rep.label)


@unittest.skipUnless(assets_ready(), "test assets are not present")
class SummaryContractTest(unittest.TestCase):
    """node_summary and representation_summary are shared by the UI and the CLI."""

    def test_node_summary_fields_and_values(self):
        # type: () -> None
        res = loaded("D")
        for node in range(res.node_count()):
            data = res.node_summary(node)
            self.assertEqual(set(data), NODE_SUMMARY_KEYS)
            text = json.dumps(data, sort_keys=True)
            self.assertTrue(text.isascii(), "node summary is not ASCII")
            self.assertEqual(data["node"], node)
            self.assertEqual(data["leaf"], res.is_leaf(node))
            # B09/B20: the two keys that named the retired representation vocabulary are
            # voxel_representations and mesh_representation, and nothing in a format 4
            # container states a source identity, so the boundary refuses ``part`` outright
            # (docs/FORMAT.md 4).
            self.assertEqual(data["voxel_representations"], facade(res, "node_voxel_representations")(node))
            self.assertEqual(data["voxel_levels"], len(data["voxel_representations"]))
            self.assertEqual(data["mesh_representation"], node_mesh_row(res, node))
            self.assertEqual(data["instance"], res.node_instance(node))
            self.assertEqual(data["representations"], len(res.representations(node)))
            self.assertEqual(
                data["representation_labels"], [rep.label for rep in res.representations(node)]
            )
            self.assertEqual(
                data["default_representation"],
                representation_dict(res.default_representation(node)),
            )
            children = res.node_children(node)
            self.assertEqual(data["child0"], children[0] if children else None)
            self.assertEqual(data["child1"], children[1] if len(children) > 1 else None)
            # Ownership in v4 runs the other way round: the node names the instance it
            # places, and the leaf nodes that name a mesh row are what say which source
            # source mesh that row is. So the claim to check is that a node with no placement
            # has no mesh of its own either, which is the surviving half of the old
            # instance/source-mesh equality (docs/FORMAT.md 4, measured: 1180/786/617/145
            # internal nodes name no instance and no mesh row).
            if data["instance"] is None:
                self.assertIsNone(data["mesh_representation"], "node %d" % node)
                self.assertNotIn("part", data, "v4 has no part id to report")
            else:
                self.assertEqual(
                    int(res.nodes[node][NODE_MESH_FIELD]),
                    -1 if data["mesh_representation"] is None else data["mesh_representation"],
                    "node %d" % node,
                )
            if data["default_representation"] is None:
                self.assertIsNone(data["space"])
            else:
                self.assertEqual(
                    data["space"],
                    facade(res, "representation_space")(row_id(data["default_representation"])),
                )
            self.assertEqual(len(data["bounds"]), 2)
            self.assertEqual(len(data["lod_sphere"]), 4)

    def test_node_summary_agrees_with_the_stored_records(self):
        # type: () -> None
        res = loaded("D")
        rec = res.nodes[4]
        data = res.node_summary(4)
        self.assertEqual(data["mip_level"], int(rec["mip_level"]))
        self.assertEqual(data["lod_error"], float(rec["lod_error"]))
        self.assertEqual(data["parent_lod_error"], float(rec["parent_lod_error"]))
        self.assertEqual(data["bounds"][0], [float(v) for v in rec["bounds_min"]])
        self.assertEqual(data["bounds"][1], [float(v) for v in rec["bounds_max"]])
        self.assertEqual(data["lod_sphere"], [float(v) for v in rec["lod_sphere"]])

    def test_representation_summary_from_representation_and_from_index(self):
        # type: () -> None
        res = loaded("D")
        seen = set()
        for node in (0, 1, res.node_count() - 1):
            for rep in res.representations(node):
                by_rep = facade(res, "representation_summary")(rep)
                by_index = facade(res, "representation_summary")(row_of(rep))
                self.assertEqual(set(by_rep), REPRESENTATION_SUMMARY_KEYS)
                self.assertEqual(set(by_index), REPRESENTATION_SUMMARY_KEYS)
                text = json.dumps(by_rep, sort_keys=True)
                self.assertTrue(text.isascii(), "representation summary is not ASCII")
                json.loads(text)
                self.assertEqual(by_rep["label"], rep.label)
                self.assertEqual(by_rep["lod_error"], rep.lod_error)
                self.assertIsNone(by_index["label"])
                self.assertIsNone(by_index["node"])
                self.assertEqual(by_rep["node"], node)
                base = dict(by_rep)
                base.pop("label")
                base.pop("node")
                other = dict(by_index)
                other.pop("label")
                other.pop("node")
                self.assertEqual(base, other)
                rec = rep_rows(res)[row_of(rep)]
                voxel = rep.kind == "voxel"
                self.assertEqual(by_rep["kind"], rep.kind)
                self.assertEqual(by_rep["space"], facade(res, "representation_space")(row_of(rep)))
                self.assertEqual(by_rep["vertices"], int(rec["num_verts"]))
                self.assertEqual(by_rep["triangles"], int(rec["num_tris"]))
                self.assertEqual(by_rep["indices"], int(rec["num_tris"]) * 3)
                self.assertEqual(by_rep["voxels"], int(rec["num_voxels"]))
                self.assertEqual(by_rep["bricks"], int(rec["num_bricks"]))
                self.assertEqual(
                    by_rep["elements"],
                    by_rep["bricks"] if voxel else by_rep["triangles"],
                    rep.label,
                )
                self.assertEqual(
                    by_rep["material_runs"],
                    len(representation_material_ranges(res, row_of(rep))),
                    rep.label,
                )
                self.assertEqual(
                    by_rep["attribute_stride"], int(rec["attribute_stride"]), rep.label
                )
                # FORMAT 5: the colour lane exists in every record, so ``has_colors`` is the
                # flag the decoded geometry obeys -- the header's for a mesh row, always on for
                # a voxel row, whose lane carries the baked shading and the NDF alpha.
                self.assertEqual(
                    by_rep["has_colors"],
                    bool(res.has_vertex_colors) or voxel,
                    rep.label,
                )
                self.assertEqual(
                    res.geometry(row_of(rep)).colors is not None,
                    by_rep["has_colors"],
                    "representation %s summary and geometry disagree about the colour channel"
                    % rep.label,
                )
                self.assertEqual(
                    len(by_rep["uv_scale"]), min(4, res.num_tex_coords), rep.label
                )
                seen.add(row_of(rep))
        self.assertGreaterEqual(len(seen), 3)

    def test_representation_summary_matches_decoded_geometry(self):
        # type: () -> None
        res = loaded("D")
        for representation in (0, 1, 15, 20):
            data = facade(res, "representation_summary")(representation)
            geo = res.geometry(representation)
            info = geo.to_info()
            self.assertEqual(data["bricks"], info["bricks"])
            self.assertEqual(data["kind"], info["kind"])
            self.assertEqual(data["space"], info["space"])
            self.assertEqual(data["lod_error"], info["lod_error"])
            self.assertEqual(data["materials"], sorted(set(int(m) for m in geo.element_material)))
            self.assertEqual(
                data["material_names"], [res.material_names[i] for i in data["materials"]]
            )
            self.assertTrue(data["materials"], "representation_index %d names no material" % representation)
            self.assertLess(max(data["materials"]), res.num_materials)
            self.assertEqual(data["has_tangents"], res.has_tangents)
            self.assertEqual(data["has_vertex_colors"], res.has_vertex_colors)
            # The element count is the granularity 10.12 turns on: one entry per
            # triangle for a mesh, one entry per brick for a voxel, so for a voxel
            # representation it matches ``bricks`` and never the box count.
            voxel = data["kind"] == "voxel"
            self.assertEqual(
                data["elements"],
                data["bricks"] if voxel else data["triangles"],
                "representation %d element count picked the wrong unit" % representation,
            )
            self.assertEqual(data["elements"], info["elements"], representation)
            self.assertEqual(data["elements"], int(geo.element_material.size), representation)
            runs = representation_material_ranges(res, representation)
            self.assertEqual(data["material_runs"], len(runs), representation)
            self.assertGreaterEqual(data["material_runs"], len(data["materials"]), representation)
            if len(runs):
                self.assertEqual(
                    int(np.sum(runs["num_elements"])), data["elements"], representation
                )
            else:
                self.assertEqual(data["materials"], [], representation)

    def test_representation_summary_refuses_out_of_range(self):
        # type: () -> None
        res = loaded("D")
        for representation in (-1, -9, facade(res, "representation_count")(), facade(res, "representation_count")() + 3):
            with self.assertRaises(AtreeFormatError):
                facade(res, "representation_summary")(representation)


@unittest.skipUnless(assets_ready(), "test assets are not present")
class VoxelBrickIndexTest(unittest.TestCase):
    """brick_counts and voxel_brick_index must agree with the packed masks."""

    def test_brick_arrays_are_consistent_for_every_voxel_representation(self):
        # type: () -> None
        res = loaded("D")
        checked = 0
        empty = 0
        for representation in range(facade(res, "representation_count")()):
            if not facade(res, "is_voxel_representation")(representation):
                continue
            geo = res.geometry(representation)
            rec = rep_rows(res)[representation]
            self.assertEqual(geo.brick_counts.dtype, np.int32, representation)
            self.assertEqual(geo.voxel_brick_index.dtype, np.int64, representation)
            self.assertEqual(geo.brick_count, int(rec["num_bricks"]), representation)
            self.assertEqual(int(geo.brick_counts.sum()), geo.vertex_count, representation)
            self.assertEqual(geo.voxel_brick_index.size, geo.vertex_count, representation)
            self.assertEqual(geo.element_material.size, geo.brick_count, representation)
            self.assertTrue(np.all(np.diff(geo.voxel_brick_index) >= 0), representation)
            if geo.brick_count == 0:
                # A BVH proxy that collapsed has no brick to bound, so the per brick claims are
                # vacuous and the emptiness is the assertion.
                self.assertEqual(geo.brick_counts.size, 0, representation)
                self.assertEqual(geo.vertex_count, 0, representation)
                self.assertEqual(geo.element_material.size, 0, representation)
                empty += 1
                continue
            self.assertGreaterEqual(int(geo.brick_counts.min()), 1, representation)
            self.assertLessEqual(int(geo.brick_counts.max()), 64, representation)
            np.testing.assert_array_equal(
                np.bincount(geo.voxel_brick_index, minlength=geo.brick_count),
                geo.brick_counts,
                err_msg="representation %d" % representation,
            )
            np.testing.assert_array_equal(
                np.repeat(np.arange(geo.brick_count, dtype=np.int64), geo.brick_counts),
                geo.voxel_brick_index,
                err_msg="representation %d" % representation,
            )
            checked += 1
        self.assertEqual(checked + empty, facade(res, "representation_count")() - 3, "D has three mesh representations")
        self.assertEqual(empty, len(EMPTY_VOXEL_ROWS["D"]), "the empty proxy rows moved")

    def test_brick_index_matches_the_bit_reversed_occupancy_mask(self):
        # type: () -> None
        res = loaded("D")
        for representation in (0, 15, 20, 24):
            if not facade(res, "is_voxel_representation")(representation):
                continue
            rec = rep_rows(res)[representation]
            geo = res.geometry(representation)
            bricks = res.bricks[
                int(rec["brick_offset"]) : int(rec["brick_offset"]) + geo.brick_count
            ]
            mask = D.brick_voxel_mask64(
                bricks["voxel_mask"][:, 0], bricks["voxel_mask"][:, 1]
            )
            grid = D.occupancy_grid(mask)
            np.testing.assert_array_equal(
                grid.sum(axis=1).astype(np.int32), geo.brick_counts, err_msg=str(representation)
            )
            origin, block_max, offsets, brick_index, _counts, _mask = D.brick_fields(
                bricks["voxel_mask"][:, 0],
                bricks["voxel_mask"][:, 1],
                bricks["position_and_max"][:, 0],
                bricks["position_and_max"][:, 1],
            )
            np.testing.assert_array_equal(brick_index, geo.voxel_brick_index)
            lod_error = float(rec["lod_error"])
            for brick in range(min(4, geo.brick_count)):
                bits = np.flatnonzero(grid[brick])
                local = np.empty((bits.size, 3), dtype=np.float32)
                local[:, 0] = bits & 3
                local[:, 1] = (bits >> 2) & 3
                local[:, 2] = (bits >> 4) & 3
                expected = (origin[brick].astype(np.float32) + local + 0.5) * np.float32(
                    lod_error
                )
                owned = geo.positions[geo.voxel_brick_index == brick]
                self.assertEqual(owned.shape, expected.shape, "%s/%d" % (representation, brick))
                np.testing.assert_allclose(owned, expected, atol=1e-5, rtol=0)
                start = int(geo.brick_counts[:brick].sum())
                np.testing.assert_array_equal(
                    np.flatnonzero(geo.voxel_brick_index == brick),
                    np.arange(start, start + owned.shape[0]),
                    err_msg="representation %d brick %d voxel run" % (representation, brick),
                )

    def test_mesh_geometry_has_empty_brick_arrays(self):
        # type: () -> None
        res = loaded("D")
        mesh = [c for c in range(facade(res, "representation_count")()) if not facade(res, "is_voxel_representation")(c)]
        self.assertTrue(mesh)
        for representation in mesh:
            geo = res.geometry(representation)
            self.assertEqual(geo.brick_counts.size, 0, representation)
            self.assertEqual(geo.voxel_brick_index.size, 0, representation)
            self.assertEqual(geo.brick_count, 0, representation)
            self.assertEqual(geo.to_info()["bricks"], 0, representation)
            self.assertGreater(geo.indices.size, 0, representation)

    def test_geometry_fields_are_the_declared_set(self):
        # type: () -> None
        names = [field.name for field in dataclasses.fields(Geometry)]
        self.assertEqual(
            names,
            [
                "representation_index",
                "kind",
                "space",
                "lod_error",
                "positions",
                "indices",
                "normals",
                "tangents",
                "colors",
                "uv_sets",
                "element_material",
                "voxel_size",
                "bounds",
                "brick_counts",
                "voxel_brick_index",
                # Contract 10.67: the brick's own range, so the renderer can draw one box
                # per stored brick instead of re-deriving a lattice from float centers.
                "brick_origin",
                "brick_extent",
                "voxel_ndf",
            ],
        )
        self.assertEqual(
            set(Geometry(1, "voxel", LOCAL_SPACE, 0.5).to_info()),
            {
                "representation_index",
                "kind",
                "space",
                "lod_error",
                "vertices",
                "indices",
                "has_tangents",
                "has_colors",
                "uv_sets",
                "elements",
                "voxel_size",
                "bricks",
                "bounds",
            },
        )


@NeedsSynth
class SyntheticAttributeTest(unittest.TestCase):
    """Attribute mixes the shipped assets never show, from dev4's writer."""

    @classmethod
    def setUpClass(cls):
        # type: () -> None
        cls.tmp = tempfile.TemporaryDirectory(prefix="atree_synth_")
        cls.dir = Path(cls.tmp.name)
        synth_assets, synth_atree = SYNTH
        cls.assets = {}  # type: dict
        for num_uv, tang, colors in (
            (4, True, True),
            (2, True, False),
            (1, False, False),
            (0, False, True),
        ):
            start = time.perf_counter()
            path, manifest = write_combo_asset(
                synth_assets, synth_atree, cls.dir, num_uv, tang, colors, compress=True
            )
            _record("synth write uv%d" % num_uv, time.perf_counter() - start)
            start = time.perf_counter()
            res = AtreeResource.load(str(path))
            _record("synth load uv%d" % num_uv, time.perf_counter() - start)
            cls.assets[(num_uv, tang, colors)] = (path, manifest, res)

    @classmethod
    def tearDownClass(cls):
        # type: () -> None
        cls.tmp.cleanup()

    def test_header_flags_round_trip(self):
        # type: () -> None
        for (num_uv, tang, colors), (_path, manifest, res) in self.assets.items():
            self.assertEqual(res.num_tex_coords, num_uv)
            self.assertEqual(res.has_tangents, tang)
            self.assertEqual(res.has_vertex_colors, colors)
            self.assertEqual(manifest["has_tangents"], tang)
            self.assertEqual(manifest["num_tex_coords"], num_uv)
            self.assertEqual(res.compressed, True)
            self.assertEqual(res.material_names, manifest["material_names"])

    def test_geometry_stride_follows_the_header_for_both_kinds(self):
        # type: () -> None
        """FORMAT 5 has one record shape: normal, tangent?, colour, then one lane per UV set.

        The colour lane is unconditional, so the stride never depends on
        ``has_vertex_colors``. What the flag decides is whether a mesh row hands back a colour
        field; a voxel row always does, because its alpha lane is real data (NDF and coverage).
        The four mixes of the loop are the only place the viewer sees 8, 12, 20 and 28 byte
        records, because the shipped tiers are all 12.
        """
        for (num_uv, tang, colors), (_path, manifest, res) in self.assets.items():
            derived = 4 + (4 if tang else 0) + 4 + 4 * num_uv
            for representation in range(facade(res, "representation_count")()):
                rec = rep_rows(res)[representation]
                geo = res.geometry(representation)
                voxel = bool(facade(res, "is_voxel_representation")(representation))
                self.assertEqual(int(rec["attribute_stride"]), derived, str(representation))
                self.assertEqual(manifest["attribute_stride"], derived, str(representation))
                self.assertEqual(geo.tangents is not None, tang, str(representation))
                self.assertEqual(
                    geo.colors is not None, bool(colors) or voxel,
                    "uv%d t%d c%d row %d disagrees with the flag about the colour field"
                    % (num_uv, int(tang), int(colors), representation),
                )
                self.assertEqual(len(geo.uv_sets), num_uv, str(representation))
                self.assertEqual(geo.normals.shape, (geo.vertex_count, 3), str(representation))
                if tang:
                    self.assertEqual(geo.tangents.shape, (geo.vertex_count, 4))
                    w = np.unique(np.round(np.asarray(geo.tangents)[:, 3], 6))
                    self.assertTrue(set(w).issubset({-1.0, 1.0}), w)
                if geo.colors is None:
                    continue
                self.assertEqual(geo.colors.shape, (geo.vertex_count, 4), str(representation))
                if colors:
                    self.assertGreaterEqual(float(geo.colors.min()), 0.0)
                    self.assertLessEqual(float(geo.colors.max()), 1.0)
                else:
                    # The flag off case is white, not absent: the lane is there either way.
                    # Only the three colour channels, though -- the alpha lane of a voxel
                    # record is the NDF anisotropy and the coverage flag, so a file built
                    # with either on carries real numbers there with no source colours.
                    np.testing.assert_array_equal(
                        geo.colors[:, :3], np.ones((geo.vertex_count, 3), dtype=np.float32),
                        err_msg="uv%d t%d colour is not the white default" % (num_uv, tang),
                    )
                    self.assertGreaterEqual(float(geo.colors[:, 3].min()), 0.0)
                    self.assertLessEqual(float(geo.colors[:, 3].max()), 1.0)
            mesh = manifest["mesh"]
            for uv in res.geometry(mesh).uv_sets:
                self.assertEqual(uv.shape, (res.geometry(mesh).vertex_count, 2))

    def test_voxel_rows_share_the_mesh_record_and_the_stream(self):
        # type: () -> None
        """One stream, one stride, mesh rows first: the row's attribute base is its own."""
        for (num_uv, tang, _colors), (_path, manifest, res) in self.assets.items():
            derived = 4 + (4 if tang else 0) + 4 + 4 * num_uv
            mesh = rep_rows(res)[manifest["mesh"]]
            self.assertEqual(int(mesh["attribute_stride"]), derived)
            # The mesh block and the voxel ladders are consecutive runs of one stream:
            # walking them in row order must land on the next row's byte offset exactly.
            cursor = int(mesh["attribute_offset"]) + int(mesh["num_verts"]) * derived
            for representation in manifest["levels"]:
                rec = rep_rows(res)[representation]
                geo = res.geometry(representation)
                self.assertEqual(int(rec["attribute_stride"]), derived, str(representation))
                self.assertEqual(
                    int(rec["attribute_offset"]), cursor,
                    "row %d does not continue the one attribute stream" % representation,
                )
                cursor += int(rec["num_voxels"]) * derived
                self.assertIsNotNone(geo.colors, "voxel color slot vanished at uv%d" % num_uv)
                self.assertEqual(geo.colors.shape, (geo.vertex_count, 4))
                self.assertEqual(geo.tangents is not None, tang)
                self.assertEqual(len(geo.uv_sets), num_uv)
                self.assertEqual(geo.brick_count, int(rec["num_bricks"]))
                self.assertEqual(int(geo.brick_counts.sum()), geo.vertex_count)
                # The row's first brick starts at 0 inside the row, not at its base.
                bricks = res.bricks[
                    int(rec["brick_offset"]) : int(rec["brick_offset"]) + int(rec["num_bricks"])
                ]
                self.assertEqual(int(bricks["vertex_offset"][0]), 0, str(representation))
                self.assertEqual(
                    int(bricks["vertex_offset"][-1]) + int(geo.brick_counts[-1]),
                    int(rec["num_voxels"]),
                    "row %d last brick does not close its own voxel count" % representation,
                )
                summary = facade(res, "representation_summary")(representation)
                self.assertTrue(summary["has_colors"])
                self.assertEqual(summary["kind"], "voxel")
                self.assertEqual(summary["space"], LOCAL_SPACE)
                self.assertEqual(summary["has_vertex_colors"], res.has_vertex_colors)
            self.assertEqual(
                cursor, res.attributes.size, "the stream holds more rows than the rows claim"
            )

    def test_vertex_color_flag_is_the_header_answer(self):
        # type: () -> None
        """The flag says whether the colour lane holds real data, on a mesh row.

        Format 5 always carries the lane in the record, so the flag cannot remove bytes from the
        stream; what it decides is whether the reader hands back a colour field for a mesh row.
        A voxel row's colour is real even when the flag is off (the alpha channel is the NDF or
        the occupancy), which is the other half of the same rule.
        """
        for (_num_uv, _tang, colors), (_path, _manifest, res) in self.assets.items():
            self.assertEqual(res.has_vertex_colors, colors)
            meshes = [
                c for c in range(facade(res, "representation_count")()) if not facade(res, "is_voxel_representation")(c)
            ]
            voxels = [
                c for c in range(facade(res, "representation_count")()) if facade(res, "is_voxel_representation")(c)
            ]
            summary = facade(res, "representation_summary")(meshes[0])
            self.assertEqual(summary["has_vertex_colors"], colors)
            self.assertEqual(summary["has_colors"], bool(colors))
            self.assertEqual(res.geometry(meshes[0]).colors is not None, bool(colors))
            for row in voxels:
                voxel_summary = facade(res, "representation_summary")(row)
                self.assertTrue(voxel_summary["has_colors"])
                self.assertIsNotNone(res.geometry(row).colors, "voxel colour lane was dropped")

    def test_tangent_and_uv_values_survive_the_round_trip(self):
        # type: () -> None
        _path, manifest, res = self.assets[(4, True, True)]
        geo = res.geometry(manifest["mesh"])
        self.assertEqual(len(geo.uv_sets), 4)
        info = res.decode_info(manifest["mesh"])
        for index, uv in enumerate(geo.uv_sets):
            low, high = D.decode_uv_range(
                info["uv_scale"][index], info["uv_bias"][index], res.uv_bits
            )
            self.assertGreaterEqual(float(uv[:, 0].min()), float(low[0]) - 1e-5)
            self.assertLessEqual(float(uv[:, 1].max()), float(high[1]) + 1e-5)
        self.assertLess(int(geo.indices.max()), geo.vertex_count)
        length = np.linalg.norm(np.asarray(geo.normals), axis=1)
        self.assertLess(float(np.abs(length - 1.0).max()), 1e-3)

@NeedsSynth
class SyntheticHierarchyTest(unittest.TestCase):
    """Hierarchy order, default picks and the brick torture asset.

    The shipped files only carry one or two voxel levels per leaf, so the
    fine to coarse rule and the empty geometry cases are checked against trees
    built by dev4's writer, which is the only asset source with a leaf that owns
    no mesh and a branch that owns no proxy.
    """

    @classmethod
    def setUpClass(cls):
        # type: () -> None
        cls.tmp = tempfile.TemporaryDirectory(prefix="atree_tree_")
        cls.dir = Path(cls.tmp.name)
        synth_assets, synth_atree = SYNTH
        start = time.perf_counter()
        cls.tiny = cls.dir / "tiny_tree.atree"
        cls.tiny_manifest = synth_assets.write_default_asset(str(cls.tiny), compress=True)
        cls.rules, cls.rule_ids = write_rules_asset(
            synth_assets, synth_atree, cls.dir, compress=False
        )
        cls.torture = cls.dir / "brick_torture.atree"
        cls.torture_manifest = synth_assets.write_torture_asset(
            str(cls.torture), compress=True
        )
        _record("synth write trees", time.perf_counter() - start)
        start = time.perf_counter()
        cls.tiny_res = AtreeResource.load(str(cls.tiny))
        cls.rules_res = AtreeResource.load(str(cls.rules))
        cls.torture_res = AtreeResource.load(str(cls.torture))
        _record("synth load trees", time.perf_counter() - start)

    @classmethod
    def tearDownClass(cls):
        # type: () -> None
        cls.tmp.cleanup()

    def test_stored_voxel_order_is_fine_to_coarse(self):
        # type: () -> None
        """The same inversion on trees the fixture builds, where ties are deliberate.

        ``synth_atree.order_voxel_chain`` sorts a chain by lod_error ascending and is
        stable on equal errors, so the writer's own manifest order is the expectation;
        docs/FORMAT.md 4 fixes the direction and decision E allows the equal steps that
        ``write_rules_asset`` plants. Strictness would be a claim about the fixture, not
        about the format, so it is not asserted.
        """
        for res in (self.tiny_res, self.torture_res, self.rules_res):
            for node in range(res.node_count()):
                stored = facade(res, "node_voxel_representations")(node)
                reps = res.representations(node)
                voxels = [rep for rep in reps if rep.kind == "voxel"]
                self.assertEqual([row_of(rep) for rep in voxels], stored)
                errors = [rep.lod_error for rep in voxels]
                self.assertTrue(
                    all(a <= b for a, b in zip(errors, errors[1:])),
                    "%s node %d levels are not fine to coarse: %s"
                    % (res, node, errors),
                )
                for lod_index, rep in enumerate(voxels):
                    self.assertEqual(
                        rep.label,
                        "node %d voxel LOD %d (%.4f)" % (node, lod_index, rep.lod_error),
                    )
                    self.assertEqual(
                        rep.lod_error, float(rep_rows(res)["lod_error"][row_of(rep)])
                    )
                if res.is_leaf(node) and facade(res, "node_mesh_representation")(node) is not None:
                    self.assertEqual(reps[-1].kind, "mesh")
                    self.assertEqual(row_of(reps[-1]), facade(res, "node_mesh_representation")(node))
                    self.assertEqual(reps[-1].lod_error, 0.0)
                    self.assertEqual(len(voxels), len(reps) - 1)
                else:
                    self.assertEqual(len(voxels), len(reps))

    def test_default_representation_of_a_built_tree(self):
        # type: () -> None
        res = self.rules_res
        ids = self.rule_ids
        root = res.default_representation(ids["root"])
        self.assertEqual(row_of(root), ids["proxy"])
        self.assertEqual(root.kind, "voxel")
        self.assertEqual(facade(res, "representation_space")(row_of(root)), ASSEMBLY_SPACE)
        self.assertIsNone(res.default_representation(ids["bare"]))
        mesh_leaf = res.default_representation(ids["mesh_leaf"])
        self.assertEqual(row_of(mesh_leaf), ids["mesh"])
        self.assertEqual(mesh_leaf.kind, "mesh")
        self.assertEqual(facade(res, "representation_space")(row_of(mesh_leaf)), LOCAL_SPACE)
        voxel_leaf = res.default_representation(ids["voxel_leaf"])
        self.assertEqual(row_of(voxel_leaf), ids["fine"])
        self.assertEqual(voxel_leaf.kind, "voxel")
        self.assertIsNone(res.default_representation(ids["empty_leaf"]))
        self.assertEqual(self.rules_res.node_summary(ids["bare"])["default_representation"], None)
        self.assertEqual(self.rules_res.node_summary(ids["bare"])["representations"], 0)
        self.assertEqual(self.rules_res.node_summary(ids["bare"])["space"], None)
        self.assertFalse(res.is_leaf(ids["root"]))
        self.assertFalse(res.is_leaf(ids["bare"]))
        for leaf in (ids["mesh_leaf"], ids["voxel_leaf"], ids["empty_leaf"]):
            self.assertTrue(res.is_leaf(leaf))
            self.assertEqual(res.node_children(leaf), [])
        self.assertEqual(res.node_children(ids["root"]), [ids["bare"], ids["empty_leaf"]])
        self.assertEqual(res.node_children(ids["bare"]), [ids["mesh_leaf"], ids["voxel_leaf"]])
        # The summary lists the stored chain, and the stored chain is fine to coarse
        # whatever order the caller passed: ``write_rules_asset`` asked for
        # ``[coarse, fine]``, and ``synth_atree.order_voxel_chain`` (fixtures file, def
        # ``order_voxel_chain``) sorts a node's levels by lod_error ascending before
        # writing them, which is docs/CONTRACT.md 10.79 in the writer. So the answer is
        # ``[fine, coarse]`` from the bytes, not a restatement of what the reader returns.
        self.assertEqual(
            res.node_summary(ids["mesh_leaf"])["voxel_representations"],
            [ids["fine"], ids["coarse"]],
        )
        self.assertEqual(res.node_summary(ids["root"])["space"], ASSEMBLY_SPACE)
        self.assertEqual(res.node_summary(ids["mesh_leaf"])["space"], LOCAL_SPACE)

    def test_a_branch_without_geometry_reports_none(self):
        # type: () -> None
        res = self.rules_res
        summary = res.node_summary(self.rule_ids["empty_leaf"])
        self.assertEqual(set(summary), NODE_SUMMARY_KEYS)
        self.assertTrue(summary["leaf"])
        self.assertEqual(summary["voxel_representations"], [])
        self.assertEqual(summary["voxel_levels"], 0)
        self.assertIsNone(summary["mesh_representation"])
        self.assertEqual(summary["representation_labels"], [])
        self.assertEqual(json.loads(json.dumps(summary, sort_keys=True)), summary)
        geometry = res.geometry(self.rule_ids["fine"])
        self.assertTrue(geometry.is_voxel)
        self.assertEqual(geometry.space, LOCAL_SPACE)

    def test_shared_mesh_keeps_the_lowest_owner_node(self):
        # type: () -> None
        res = self.tiny_res
        mesh = self.tiny_manifest["nodes"][2][NODE_MESH_FIELD]
        owners = [
            node for node in range(res.node_count()) if facade(res, "node_mesh_representation")(node) == int(mesh)
        ]
        self.assertEqual(len(owners), 2)
        summary = facade(res, "representation_summary")(int(mesh))
        self.assertEqual(summary["owner_node"], min(owners))
        for node in owners:
            rep = res.default_representation(node)
            self.assertEqual(row_of(rep), int(mesh))
            self.assertEqual(facade(res, "representation_summary")(rep)["node"], node)
            self.assertEqual(facade(res, "representation_summary")(rep)["label"], rep.label)

    def test_brick_torture_counts_and_extreme_origins(self):
        # type: () -> None
        res = self.torture_res
        self.assertEqual(res.num_tex_coords, 2)
        self.assertTrue(res.has_tangents)
        self.assertFalse(res.has_vertex_colors)
        full = None
        for representation in range(facade(res, "representation_count")()):
            if not facade(res, "is_voxel_representation")(representation):
                continue
            geo = res.geometry(representation)
            self.assertEqual(geo.brick_count, facade(res, "representation_summary")(representation)["bricks"])
            self.assertEqual(int(geo.brick_counts.sum()), geo.vertex_count)
            self.assertEqual(
                np.repeat(np.arange(geo.brick_count, dtype=np.int64), geo.brick_counts).size,
                geo.voxel_brick_index.size,
            )
            if int(geo.brick_counts.max()) == 64:
                full = representation
        self.assertIsNotNone(full, "no fully occupied brick survived the round trip")
        rec = rep_rows(res)[full]
        geo = res.geometry(full)
        bricks = res.bricks[
            int(rec["brick_offset"]) : int(rec["brick_offset"]) + geo.brick_count
        ]
        row = int(np.flatnonzero(np.asarray(geo.brick_counts) == 64)[0])
        mask = D.brick_voxel_mask64(
            bricks["voxel_mask"][row][0], bricks["voxel_mask"][row][1]
        )
        self.assertEqual(int(np.asarray(mask).item()), (1 << 64) - 1)
        start = int(np.asarray(geo.brick_counts)[:row].sum())
        block = geo.positions[start : start + 64]
        origin = D.brick_fields(
            bricks["voxel_mask"][row][0],
            bricks["voxel_mask"][row][1],
            bricks["position_and_max"][row][0],
            bricks["position_and_max"][row][1],
        )[0]
        # Storage order inside a brick is ascending mask bit, and the bit index is
        # ``x | y << 2 | z << 4``, so x cycles fastest and z changes last.
        grid = np.stack(
            [
                np.tile(np.arange(4, dtype=np.float32), 16),
                np.tile(np.repeat(np.arange(4, dtype=np.float32), 4), 4),
                np.repeat(np.arange(4, dtype=np.float32), 16),
            ],
            axis=1,
        )
        expected = (origin.astype(np.float32) + grid + 0.5) * np.float32(
            float(rec["lod_error"])
        )
        np.testing.assert_allclose(block, expected, atol=1e-5, rtol=0)

    def test_torture_positions_cross_the_sign_boundary(self):
        # type: () -> None
        res = self.torture_res
        origin = D.brick_fields(
            res.bricks["voxel_mask"][:, 0],
            res.bricks["voxel_mask"][:, 1],
            res.bricks["position_and_max"][:, 0],
            res.bricks["position_and_max"][:, 1],
        )[0]
        self.assertLessEqual(int(origin.min()), -262144)
        self.assertGreaterEqual(int(origin.max()), 262143)
        extreme = int(np.flatnonzero(np.asarray(origin).min(axis=1) <= -262144)[0])
        leaf = [n for n in range(res.node_count()) if res.is_leaf(n)][0]
        for representation in range(facade(res, "representation_count")()):
            if not facade(res, "is_voxel_representation")(representation):
                continue
            geo = res.geometry(representation)
            self.assertEqual(geo.vertex_count, int(rep_rows(res)["num_voxels"][representation]))
            self.assertTrue(np.all(np.isfinite(geo.positions)))
            if representation_has_brick(res, representation, extreme):
                self.assertGreater(
                    float(np.abs(geo.positions).max()), 1e4, "sign boundary lost"
                )
                self.assertEqual(
                    res.assembly_bounds(leaf, representation).shape, (2, 3)
                )

    def test_summary_fields_hold_for_synthetic_assets(self):
        # type: () -> None
        res = self.tiny_res
        for node in range(res.node_count()):
            summary = res.node_summary(node)
            self.assertEqual(set(summary), NODE_SUMMARY_KEYS)
            json.dumps(summary, sort_keys=True)
            rep = res.default_representation(node)
            self.assertEqual(
                summary["default_representation"], representation_dict(rep)
            )
            representation_index = facade(res, "representation_summary")(rep)
            self.assertEqual(set(representation_index), REPRESENTATION_SUMMARY_KEYS)
            self.assertEqual(representation_index["representation_index"], row_of(rep))
            self.assertEqual(representation_index["kind"], rep.kind)
            geometry = res.geometry(row_of(rep))
            self.assertEqual(representation_index["bricks"], geometry.brick_count)
            self.assertEqual(representation_index["has_colors"], geometry.colors is not None)
            self.assertEqual(representation_index["num_tex_coords"], len(geometry.uv_sets))
            self.assertEqual(representation_index["has_tangents"], geometry.tangents is not None)
            self.assertEqual(representation_index["elements"], len(geometry.element_material))
            self.assertEqual(representation_index["elements"], geometry.to_info()["elements"])
            self.assertEqual(
                representation_index["elements"],
                representation_index["bricks"] if rep.is_voxel else representation_index["triangles"],
            )
            rows = representation_material_ranges(res, row_of(rep))
            self.assertEqual(representation_index["material_runs"], len(rows))
            self.assertGreaterEqual(representation_index["material_runs"], len(representation_index["materials"]))
            if len(rows):
                self.assertEqual(int(np.sum(rows["num_elements"])), representation_index["elements"])
                self.assertLessEqual(representation_index["material_runs"], representation_index["elements"])

    def test_material_table_of_a_synthetic_resource(self):
        # type: () -> None
        res = self.tiny_res
        table = MaterialTable.from_resource(res)
        self.assertEqual(table.names, res.material_names)
        self.assertEqual(len(table), 3)
        self.assertEqual(
            [table.double_sided(i) for i in range(len(table))], [False, False, False]
        )
        self.assertTrue(all(isinstance(p, MaterialParams) for p in table.materials))
        self.assertEqual(list(table), table.materials)


class ErrorWordingTest(unittest.TestCase):
    """Contract 9.1: a size disagreement must say bytes and show both numbers.

    The three messages live in different parts of the reader, so each is provoked
    on its own: an array table that contradicts the promised payload size, a file
    shorter than the header promises, and a payload that cannot hold every declared
    array. The wording is a contract, so the whole sentence is compared, not a
    keyword, and the filename prefix must stay.

    The base is a container this file builds from ``container.HEADER_DTYPE`` rather than an
    asset the synthetic writer produced. That is not a shortcut: all three refusals fire in
    ``parse_header`` and ``decompress_payload``, before a single array element is read, so the
    only thing a base has to carry is a header whose eleven count words, ``payload_size`` and
    bit widths agree with each other and with the format gate. Building it here also keeps the
    contract pinned on a machine whose asset set is absent, and keeps the byte arithmetic in the
    small -- an uncompressed table of a few hundred bytes, so ``needs N bytes`` is checkable by
    hand rather than by a second reader.
    """

    #: The eleven count words of the base's array table, in ``ARRAY_NAMES`` order. Nothing here
    #: is a valid node or brick row; they are widths, chosen so the table runs past the 168 byte
    #: header (which is what makes a truncated payload observable) and so the material name blob
    #: is at least ``4 * num_materials``.
    WORDS = (108, 4, 5, 6, 4, 6, 4, 60, 120, 30, 480)

    def setUp(self):
        # type: () -> None
        self.tmp = tempfile.TemporaryDirectory(prefix="atree_words_")
        self.addCleanup(self.tmp.cleanup)
        self.base = Path(self.tmp.name) / "words_base.atree"
        self.base.write_bytes(self.container_bytes(self.WORDS))
        self.raw = self.base.read_bytes()
        self.table_bytes = sum(
            int(c) * int(s) for c, s in zip(self.WORDS, C.ARRAY_ELEMENT_SIZES)
        )
        # Guard the base itself: a scaffold the reader would not accept would let every case
        # below pass on the wrong refusal, which is worse than a red.
        header, payload = C.read_container(str(self.base))
        self.assertEqual(header.payload_size, self.table_bytes)
        self.assertEqual(payload.nbytes, self.table_bytes)
        self.assertFalse(header.compressed)

    def payload_size_bytes(self, raw):
        # type: (bytes) -> int
        at = C.DOCUMENTED_OFFSETS["payload_size"]
        return int(np.frombuffer(bytes(raw[at : at + 8]), dtype="<u8")[0])

    def container_bytes(self, counts, payload_size=None, flags=0):
        # type: (tuple, Optional[int], int) -> bytes
        """A format 5 header for ``counts`` plus a payload of exactly that table's width."""
        total = sum(
            int(c) * int(s) for c, s in zip(counts, C.ARRAY_ELEMENT_SIZES)
        )
        rec = np.zeros(1, dtype=C.HEADER_DTYPE)[0]
        rec["magic"] = C.MAGIC
        rec["container_version"] = C.CONTAINER_VERSION
        rec["format_version"] = C.SUPPORTED_FORMAT_VERSIONS[0]
        rec["flags"] = flags
        rec["payload_size"] = int(total if payload_size is None else payload_size)
        rec["voxel_materials_mask"] = 3
        rec["num_rays"] = 64
        rec["separable"] = 1
        rec["voxel_ndf"] = 1
        rec["normal_bits"] = C.NORMAL_BITS_STORED
        rec["uv_bits"] = C.UV_FIELD_BITS
        rec["num_tex_coords"] = 1
        rec["num_materials"] = 2
        rec["counts"] = tuple(int(c) for c in counts)
        width = int(rec["payload_size"])
        filler = bytes(bytearray(range(256))) * (width // 256)
        filler += bytes(bytearray(range(width % 256)))
        return rec.tobytes() + filler

    def write_case(self, name, mutate=None):
        # type: (str, Optional[object]) -> Path
        raw = bytearray(self.raw)
        if mutate is not None:
            mutate(raw)
        path = Path(self.tmp.name) / name
        path.write_bytes(bytes(raw))
        return path

    def message_of(self, path):
        # type: (Path) -> str
        with self.assertRaises(AtreeFormatError) as caught:
            AtreeResource.load(str(path))
        return str(caught.exception)

    def test_array_table_contradiction_names_bytes(self):
        # type: () -> None
        # docs/CONTRACT.md 9.1 item 3 is the authority for this sentence, and the ruling that
        # froze it has landed: neither reader splices the two field offsets into the message any
        # more ("at header offset" matches no raise in the package now, only the import-time
        # layout assertion at container.py:162). The assertions below are the contract text, and
        # they are green because the product says it -- any document still spelling the retired
        # long form is docs to correct, not a matcher to satisfy.
        promised = self.payload_size_bytes(self.raw)

        def mutate(raw):
            # The eleven count words are the tail of the 168 byte header, starting at the
            # documented offset 120 (docs/FORMAT.md 2, asserted byte for byte by
            # test_documented_field_offsets). Word 1 is the instance array, so widening it
            # raises the table total by 52 bytes per added row.
            word = C.DOCUMENTED_OFFSETS["counts"] + 4 * 1
            raw[word : word + 4] = (9999).to_bytes(4, "little")

        message = self.message_of(self.write_case("bad_table_5.atree", mutate))
        self.assertTrue(message.startswith("bad_table_5.atree: "), message)
        self.assertIn("payload_size %d bytes" % promised, message)
        self.assertIn("does not match the array table, which needs ", message)
        self.assertRegex(message, r"needs \d+ bytes$")
        # And the second number is the whole table, not one element size: the base's own
        # width plus the 9995 instances the mutated word now claims.
        self.assertEqual(
            message,
            "bad_table_5.atree: payload_size %d bytes does not match the array table, which "
            "needs %d bytes"
            % (promised, self.table_bytes + 9995 * C.ARRAY_ELEMENT_SIZES[1]),
        )

    def test_the_contract_sentence_is_exact(self):
        # type: () -> None
        # The whole-string form of the same ruling: no offset clause, no trailing text, and the
        # basename prefix kept. The two producers are core/container.py (ContainerHeader
        # .validate) and cli/_fallback.py (FallbackResource._parse_header); both raise the short
        # sentence, so this equality is the guard against a third wording sneaking into either
        # one. ``payload_size`` is the only field touched, so the array table keeps its own
        # honest total and the two numbers in the message are the claim and the truth.
        promised = self.table_bytes + 4096

        def mutate(raw):
            at = C.DOCUMENTED_OFFSETS["payload_size"]
            raw[at : at + 8] = int(promised).to_bytes(8, "little")

        self.assertEqual(
            self.message_of(self.write_case("wrong_promise_5.atree", mutate)),
            "wrong_promise_5.atree: payload_size %d bytes does not match the array table, "
            "which needs %d bytes" % (promised, self.table_bytes),
        )

    def test_truncated_payload_keeps_the_promises_wording(self):
        # type: () -> None
        path = self.write_case("cut_payload_5.atree")
        path.write_bytes(self.raw[: C.HEADER_SIZE + self.table_bytes // 2])
        # This one is raised while the payload is being sized, after the header prefix has
        # already been dropped, so only the sentence itself is contract.
        self.assertEqual(
            self.message_of(path),
            "payload holds %d bytes, header promises %d bytes"
            % (self.table_bytes // 2, self.table_bytes),
        )

    def test_array_span_message_names_bytes(self):
        # type: () -> None
        header, payload = C.read_container(str(self.base))
        with self.assertRaises(AtreeFormatError) as caught:
            C.array_views(payload[: C.HEADER_SIZE], header)
        # The first array (the material name blob) still fits in 168 bytes, so the refusal names
        # the second one and all three of its numbers.
        self.assertEqual(
            str(caught.exception),
            "array %s needs %d bytes at offset %d, the payload holds %d bytes"
            % (
                C.ARRAY_NAMES[1],
                self.WORDS[1] * C.ARRAY_ELEMENT_SIZES[1],
                self.WORDS[0] * C.ARRAY_ELEMENT_SIZES[0],
                C.HEADER_SIZE,
            ),
        )


class FailurePathTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        # type: () -> None
        if not assets_ready():
            raise unittest.SkipTest("test assets are not present")
        cls.sample = ASSETS / FILES["D"]

    def setUp(self):
        # type: () -> None
        self._tmp = tempfile.TemporaryDirectory(prefix="atree_test_")
        self.addCleanup(self._tmp.cleanup)

    def write_tmp(self, data, name):
        # type: (bytes, str) -> Path
        path = Path(self._tmp.name) / name
        path.write_bytes(data)
        return path

    def assert_single_line_ascii(self, error):
        # type: (Exception) -> None
        text = str(error)
        self.assertNotIn("\n", text)
        self.assertNotIn("\r", text)
        self.assertTrue(text)
        for ch in text:
            self.assertLessEqual(ord(ch), 127, "non ASCII in: %r" % text)

    def load_expect_format_error(self, data, name):
        # type: (bytes, str) -> str
        path = self.write_tmp(data, name)
        with self.assertRaises(AtreeFormatError) as caught:
            AtreeResource.load(str(path))
        self.assert_single_line_ascii(caught.exception)
        return str(caught.exception)

    def decode_expect_format_error(self, data, row, name):
        # type: (bytes, int, str) -> str
        """Load a patched file, then refuse it where the reader actually inspects a brick.

        FORMAT 5 moved the brick chain check out of the container walk and into the voxel
        decode: ``core/resource.py::_decode_voxel_representation`` is what reads a
        ``vertex_offset``, and ``AtreeResource.load`` decodes nothing. A test that only loads
        therefore watches the wrong door -- the file is accepted and the row is refused when
        someone asks for its geometry, which is also when ``cli/_fallback.py`` refuses it.
        """
        path = self.write_tmp(data, name)
        res = AtreeResource.load(str(path))
        with self.assertRaises(AtreeFormatError) as caught:
            res.geometry(row)
        self.assert_single_line_ascii(caught.exception)
        return str(caught.exception)

    def test_missing_file_is_an_io_error(self):
        # type: () -> None
        with self.assertRaises(AtreeIoError) as caught:
            AtreeResource.load(str(Path(self._tmp.name) / "nope.atree"))
        self.assert_single_line_ascii(caught.exception)

    def test_directory_instead_of_file(self):
        # type: () -> None
        with self.assertRaises(AtreeIoError):
            AtreeResource.load(self._tmp.name)

    def test_truncated_header(self):
        # type: () -> None
        message = self.load_expect_format_error(
            self.sample.read_bytes()[:100], "trunc.atree"
        )
        self.assertIn("too short", message)

    def test_empty_file(self):
        # type: () -> None
        self.load_expect_format_error(b"", "empty.atree")

    def test_bad_magic(self):
        # type: () -> None
        def mutate(raw):
            raw[0:4] = b"XXXX"

        message = self.load_expect_format_error(patched(self.sample, mutate), "magic.atree")
        self.assertIn("magic", message)

    def test_bad_container_version(self):
        # type: () -> None
        def mutate(raw):
            raw[4:8] = (3).to_bytes(4, "little")

        message = self.load_expect_format_error(patched(self.sample, mutate), "cont.atree")
        self.assertIn("container version", message)

    def test_bad_format_version(self):
        # type: () -> None
        def mutate(raw):
            raw[8:12] = (2).to_bytes(4, "little")

        message = self.load_expect_format_error(patched(self.sample, mutate), "fmt.atree")
        self.assertIn("format version", message)

    def test_array_table_contradicts_payload_size(self):
        # type: () -> None
        def mutate(raw):
            raw[16:24] = (12345).to_bytes(8, "little")

        message = self.load_expect_format_error(patched(self.sample, mutate), "size.atree")
        self.assertIn("payload_size", message)
        self.assertIn("bytes", message)
        self.assertRegex(message, r"payload_size 12345 bytes .* needs \d+ bytes$")

    def test_bogus_tex_coord_count(self):
        # type: () -> None
        def mutate(raw):
            # num_tex_coords sits at 64 in the format 5 header (docs/FORMAT.md 2),
            # where the v3 header had it at 132 before the mesh bounds moved up.
            raw[C.DOCUMENTED_OFFSETS["num_tex_coords"] : 68] = (9).to_bytes(4, "little")

        self.load_expect_format_error(patched(self.sample, mutate), "uv.atree")

    def test_short_payload(self):
        # type: () -> None
        raw = self.sample.read_bytes()
        cut = raw[: len(raw) - 5000]
        compressed = self.load_expect_format_error(cut, "cut.atree")
        self.assertIn("payload", compressed)
        # The shipped file is lz4 framed, so a compressed cut fails inside the frame.
        # The header promise check is provoked on the same asset rewritten raw, where
        # the shortfall is plain bytes.
        header, payload = C.read_container(str(self.sample))
        base = bytearray(raw[: C.HEADER_SIZE])
        base[12:16] = (0).to_bytes(4, "little")
        message = self.load_expect_format_error(
            bytes(base) + payload.tobytes()[: payload.nbytes // 2], "short.atree"
        )
        self.assertRegex(message, r"^payload holds \d+ bytes, header promises \d+ bytes$")
        self.assertIn("header promises %d bytes" % header.payload_size, message)
        self.assertIn("payload holds %d bytes" % (payload.nbytes // 2), message)

    def test_corrupt_lz4_stream(self):
        # type: () -> None
        raw = bytearray(self.sample.read_bytes())
        # The payload begins immediately after the header, so the frame magic is at
        # HEADER_SIZE = 168 (docs/FORMAT.md 2); 240 was v3's 188 byte header plus the
        # same 52 byte gap, which no longer exists.
        frame = C.HEADER_SIZE
        self.assertEqual(bytes(raw[frame : frame + 4]), LZ4_FRAME_MAGIC)
        raw[frame : frame + 4] = b"NOTLZ4"
        message = self.load_expect_format_error(bytes(raw), "corrupt.atree")
        self.assertIn("lz4", message)

    def test_uncompressed_payload_is_accepted(self):
        # type: () -> None
        header, payload = C.read_container(str(self.sample))
        self.assertTrue(header.compressed)
        raw = bytearray(self.sample.read_bytes()[: C.HEADER_SIZE])
        raw[12:16] = (0).to_bytes(4, "little")
        path = self.write_tmp(bytes(raw) + payload.tobytes(), "raw.atree")
        res = AtreeResource.load(str(path))
        self.assertFalse(res.compressed)
        self.assertEqual(res.node_count(), 296)
        # The same asset read uncompressed must report the same table: 296 nodes and 167
        # representation rows, i.e. header count words 2 and 4 of asset D.
        self.assertEqual(facade(res, "representation_count")(), 167)
        reference = loaded("D")
        self.assertEqual(res.geometry(0).vertex_count, reference.geometry(0).vertex_count)
        np.testing.assert_array_equal(
            res.geometry(0).positions, reference.geometry(0).positions
        )
        self.assertEqual(res.material_names, reference.material_names)

    def raw_payload(self):
        # type: () -> Tuple[object, np.ndarray, Dict[str, np.ndarray]]
        """Asset D as ``(header, uncompressed payload bytes, array views)``.

        The shipped file is lz4 framed, so a payload edit has to travel through the
        container's own decode step and back out with the compression flag at offset 12
        cleared; that way no frame decoder stands between the edit and the reader.
        """
        header, payload = C.read_container(str(self.sample))
        views = C.array_views(payload, header)
        return header, payload.tobytes(), views

    def first_voxel_row(self, rows):
        # type: (np.ndarray, ) -> int
        """The lowest representation row whose ``type`` says voxels."""
        for index in range(rows.shape[0]):
            if int(rows[index]["type"]) == C.REPRESENTATION_TYPE_VOXEL:
                return index
        self.fail("asset D carries no voxel representation")

    def brick_offset_asset(self, row, step, brick=0):
        # type: (int, int, int) -> bytes
        """Asset D raw with ``step`` written into brick ``brick`` of representation ``row``.

        Format 5 makes a brick's ``vertex_offset`` local to its representation row, so the
        first brick of every voxel row sits at row zero and each later one starts where its
        predecessor's voxels end. The word is located through the container's own span table
        and brick dtype rather than a literal offset here.
        """
        header, blob, views = self.raw_payload()
        rows = views[C.ARRAY_NAMES[4]]
        bricks = views[C.ARRAY_NAMES[9]]
        slot = int(rows[row]["brick_offset"]) + brick
        self.assertLess(slot, bricks.shape[0], "representation %d names no brick" % row)
        if brick:
            self.assertGreater(
                int(bricks[slot]["vertex_offset"]), 0,
                "representation %d brick %d does not start after a predecessor" % (row, brick),
            )
        else:
            self.assertEqual(int(bricks[slot]["vertex_offset"]), 0)
        span = header.spans[9]  # slot 9 of the v5 array table is the brick array
        # ``vertex_offset`` is the last word of the 20 byte brick record, not its first: the
        # two words before it are the bit reversed occupancy mask and the packed position, so a
        # write at the record start corrupts the mask and earns a mask count refusal instead of
        # the offset refusal this case is about.
        word = (
            span.byte_offset
            + C.BRICK_DTYPE.itemsize * slot
            + C.BRICK_DTYPE.fields["vertex_offset"][1]
        )
        blob = bytearray(blob)
        blob[word : word + 4] = (step).to_bytes(4, "little")
        raw = bytearray(self.sample.read_bytes()[: C.HEADER_SIZE])
        raw[12:16] = (0).to_bytes(4, "little")
        return bytes(raw) + bytes(blob)

    def test_a_nonzero_first_brick_offset_is_refused(self):
        # type: () -> None
        _header, _blob, views = self.raw_payload()
        row = self.first_voxel_row(views[C.ARRAY_NAMES[4]])
        message = self.decode_expect_format_error(
            self.brick_offset_asset(row, 1), row, "brick_offset.atree"
        )
        self.assertIn("starts its bricks at voxel 1", message, message)
        self.assertIn("counts from the representation's own first voxel", message, message)

    def test_a_first_brick_offset_inside_the_row_is_still_refused(self):
        # type: () -> None
        """The rule is "first brick starts the row", not "first brick is in range"."""
        _header, _blob, views = self.raw_payload()
        rows = views[C.ARRAY_NAMES[4]]
        row = self.first_voxel_row(rows)
        num_voxels = int(rows[row]["num_voxels"])
        self.assertGreater(num_voxels, 2, "representation %d is one brick" % row)
        message = self.decode_expect_format_error(
            self.brick_offset_asset(row, num_voxels - 1), row, "brick_offset_in.atree"
        )
        # The claimed row is inside the representation's own range, which is exactly why a
        # bound check would let it through: it lands on the last voxel of the row rather than
        # the first, so every record after it is read one voxel late.  The offset rule names the
        # value it refused rather than where the voxel ended up, so the sentence carries the
        # number the file claims.
        self.assertIn("starts its bricks at voxel %d" % (num_voxels - 1), message, message)
        self.assertIn("counts from the representation's own first voxel", message, message)

    def test_a_later_brick_that_skips_its_predecessors_occupancy_is_refused(self):
        # type: () -> None
        """Each brick starts where the previous one's voxels end, and both readers say so.

        A jump leaves voxels with no record while still landing inside the row's bound, so a
        range check passes it; the advance is the second ordering rule of the brick table, and
        the core reader states it in the oracle's words.
        """
        from atreeviewer.cli import _fallback

        _header, _blob, views = self.raw_payload()
        rows = views[C.ARRAY_NAMES[4]]
        bricks = views[C.ARRAY_NAMES[9]]
        row = self.first_voxel_row(rows)
        num_bricks = int(rows[row]["num_bricks"])
        self.assertGreater(num_bricks, 1, "representation %d is one brick" % row)
        first = int(rows[row]["brick_offset"])
        mask0 = bricks[first]["voxel_mask"]
        held = bin(int(mask0[0]) | int(mask0[1]) << 32).count("1")
        self.assertGreater(held, 0, "representation %d starts with an empty brick" % row)
        step = held + 2
        fragment = "brick 1 starts %d voxels after brick 0, which holds %d" % (step, held)
        path = self.write_tmp(
            self.brick_offset_asset(row, step, brick=1), "brick_offset_gap.atree"
        )
        core = AtreeResource.load(str(path))
        with self.assertRaises(AtreeFormatError) as caught:
            core.geometry(row)
        self.assert_single_line_ascii(caught.exception)
        self.assertIn(fragment, str(caught.exception), str(caught.exception))
        mirror = _fallback.FallbackResource.load(str(path))
        with self.assertRaises(_fallback.AtreeFormatError) as caught:
            mirror.geometry(row)
        self.assertIn(
            fragment, str(caught.exception),
            "the fallback reader ordered a brick table the core reader refuses: %s"
            % str(caught.exception),
        )

    def test_error_types_share_a_base(self):
        # type: () -> None
        self.assertTrue(issubclass(AtreeFormatError, AtreeError))
        self.assertTrue(issubclass(AtreeIoError, AtreeError))
        self.assertTrue(issubclass(AtreeError, Exception))
        self.assertEqual(str(AtreeError("line\nbreak")), "line break")
        self.assertEqual(str(AtreeError("unicode " + chr(0xE9) + " stays")), "unicode stays")


class ReaderStrictnessTest(unittest.TestCase):
    """The silent-guess sweep: a wrong file must not be readable as a right one.

    Every case feeds the reader a shape that used to degrade into a default value
    and asserts it is refused with a one line ASCII message instead. These need no
    asset, so they run even when the shipped files are absent.
    """

    def assert_one_line(self, error):
        # type: (Exception) -> None
        text = str(error)
        self.assertNotIn("\n", text)
        self.assertNotIn("\r", text)
        self.assertTrue(text)
        self.assertTrue(all(ord(ch) <= 0x7E for ch in text), repr(text))

    def test_material_name_bytes_are_not_laundered(self):
        # type: () -> None
        clean = np.frombuffer(b"alpha\x00beta gamma\x00", dtype=np.uint8)
        self.assertEqual(C.split_material_names(clean, 2), ["alpha", "beta gamma"])
        # A printable non ASCII letter is asset data, kept as it is.
        accented = np.frombuffer("cafe\u0301\x00".encode("utf-8") + b"\x00", dtype=np.uint8)
        self.assertEqual(len(C.split_material_names(accented, 1)[0]), 5)
        broken = np.frombuffer(b"caf\xffe\x00", dtype=np.uint8)
        with self.assertRaises(AtreeFormatError) as caught:
            C.split_material_names(broken, 1)
        self.assertIn("not valid UTF-8", str(caught.exception))
        self.assert_one_line(caught.exception)
        control = np.frombuffer(b"line1\nline2\x00", dtype=np.uint8)
        with self.assertRaises(AtreeFormatError) as caught:
            C.split_material_names(control, 1)
        self.assertIn("control characters", str(caught.exception))
        self.assert_one_line(caught.exception)

    def test_material_id_outside_the_table_is_refused(self):
        # type: () -> None
        dtype = C.MATERIAL_RANGE_DTYPE
        ranges = np.array([(0, 2, 7), (2, 3, 0)], dtype=dtype)
        # Without a table size the expansion stays a pure reshape of the ranges.
        np.testing.assert_array_equal(D.element_material_from_ranges(ranges, 5), [7, 7, 0, 0, 0])
        with self.assertRaises(AtreeFormatError) as caught:
            D.element_material_from_ranges(ranges, 5, 2)
        self.assertIn("the material table has 2 entries", str(caught.exception))
        self.assert_one_line(caught.exception)
        # The id is checked before the tiling, so a bad id is reported even when
        # the ranges would not have fitted anyway.
        with self.assertRaises(AtreeFormatError):
            D.element_material_from_ranges(np.array([(0, 9, 3)], dtype=dtype), 5, 3)
        D.element_material_from_ranges(np.array([(0, 5, 1)], dtype=dtype), 5, 2)

    def test_preset_without_a_materials_list_is_refused(self):
        # type: () -> None
        with tempfile.TemporaryDirectory(prefix="atree_preset_") as tmp:
            path = Path(tmp) / "no_materials.json"
            path.write_text(
                json.dumps({"atreeviewer_material_preset": M.PRESET_FORMAT_VERSION}),
                encoding="ascii",
            )
            with self.assertRaises(AtreeFormatError) as caught:
                MaterialTable.load_preset(path)
            self.assertIn("no materials list", str(caught.exception))
            # An explicitly empty list is still an honest empty table.
            path.write_text(
                json.dumps({"atreeviewer_material_preset": M.PRESET_FORMAT_VERSION,
                            "materials": []}),
                encoding="ascii",
            )
            self.assertEqual(len(MaterialTable.load_preset(path)), 0)


class FallbackTextDecodingTest(unittest.TestCase):
    """Contract 10.24: the fallback oracle decides text exactly as the reader does.

    ``atreeviewer/cli/_fallback.py`` used ``decode("ascii", "replace")`` for the two
    text fields it owns, which is wrong in both directions at once: a corrupt byte
    became U+FFFD instead of being refused, and a legal printable accent became U+FFFD
    instead of being kept. The production rule is
    ``atreeviewer/core/container.py::_material_name`` (strict UTF-8, then no control
    characters, printable non ASCII kept) plus ``_decode_cstring`` for the fixed width
    header fields. Importing them is not available to the fallback -- the package
    ``__init__`` pulls in ``atreeviewer.core.resource``, the very module this oracle
    replaces -- so the rule is mirrored there and pinned from here: same bytes in, same
    verdict out. Non ASCII test bytes are escapes, per requirement 7.1.
    """

    @classmethod
    def setUpClass(cls):
        # type: () -> None
        if SYNTH is None:
            raise unittest.SkipTest("synthetic asset writer is not present")
        from atreeviewer.cli import _fallback

        cls.FB = _fallback
        synth_assets, _synth_atree = SYNTH
        cls._tmp = tempfile.TemporaryDirectory(prefix="atree_text_")
        cls.addClassCleanup(cls._tmp.cleanup)
        cls._seq = 0
        base = synth_assets.write_default_asset(
            str(Path(cls._tmp.name) / "base.atree"), compress=False
        )
        cls.path = str(base["path"])
        cls.clean_names = list(base["material_names"])
        header, payload = C.read_container(cls.path)
        cls.num_materials = int(header.num_materials)
        # material_names is array 0 of the table, so its blob is the payload head.
        cls.blob = payload.tobytes()[: int(header.counts[0])]

    # -- helpers --------------------------------------------------------------

    @staticmethod
    def verdict(call):
        # type: (object) -> tuple
        """('ok', value) or ('refused', exception name, message): what a reader answers."""
        try:
            return ("ok", call())
        except Exception as exc:
            return ("refused", type(exc).__name__, str(exc))

    def core_names(self, blob, count):
        # type: (bytes, int) -> object
        return lambda: C.split_material_names(np.frombuffer(blob, dtype=np.uint8), count)

    def fallback_names(self, blob, count):
        # type: (bytes, int) -> object
        read = self.FB.FallbackResource._read_material_names
        return lambda: read(blob, 0, len(blob), count)

    def assert_one_line_ascii(self, text, allow_empty=False):
        # type: (str, bool) -> None
        if not allow_empty:
            self.assertTrue(text)
        self.assertNotIn("\n", text)
        self.assertNotIn("\r", text)
        for ch in text:
            self.assertLessEqual(ord(ch), 127, "non ASCII in: %r" % text)

    def write_case(self, mutate):
        # type: (object) -> str
        """The base container with its name blob mutated, as a file both readers open."""
        blob = bytearray(self.blob)
        mutate(blob)
        raw = bytearray(Path(self.path).read_bytes())
        raw[C.HEADER_SIZE : C.HEADER_SIZE + len(self.blob)] = blob
        self._seq += 1
        path = str(Path(self._tmp.name) / ("case_%d.atree" % self._seq))
        Path(path).write_bytes(bytes(raw))
        return path

    # -- the byte classes, at the helper level --------------------------------

    def test_name_blob_verdicts_are_identical_at_the_helper_level(self):
        # type: () -> None
        cases = (
            ("valid ascii", b"alpha\x00beta gamma\x00", 2),
            ("printable non ascii", b"caf\xc3\xa9\x00", 1),
            ("invalid continuation", b"caf\xffe\x00", 1),
            ("tab", b"line1\x09line2\x00", 1),
            ("delete", b"odd\x7fname\x00", 1),
            # An embedded NUL is the separator, so the reachable shape of a lost
            # terminator is a truncated table, which both readers must refuse.
            ("no terminator", b"alpha beta gamma", 1),
        )
        for label, blob, count in cases:
            with self.subTest(label=label):
                mine = self.verdict(self.core_names(blob, count))
                other = self.verdict(self.fallback_names(blob, count))
                self.assertEqual(
                    mine[0], other[0], "%s: one reader accepted, the other refused" % label
                )
                if mine[0] == "refused":
                    self.assert_one_line_ascii(mine[2])
                    self.assert_one_line_ascii(other[2])
                if mine[0] == "ok":
                    self.assertEqual(mine[1], other[1], "%s: the decoded names differ" % label)
                    continue
                # Both refused. The exception name is what the CLI prints (controller.py
                # :421), so it has to match; the wording may, and the truncation message
                # does not, because this oracle is written from the bytes up.
                self.assertEqual(mine[1], other[1], "%s: exception types differ" % label)

    def test_refusal_wording_agrees_where_the_rule_is_the_same_rule(self):
        # type: () -> None
        for blob, reason in (
            (b"caf\xffe\x00", "material 0 name is not valid UTF-8"),
            (b"line1\x0aline2\x00", "material 0 name contains control characters"),
        ):
            with self.subTest(reason=reason):
                mine = self.verdict(self.core_names(blob, 1))
                other = self.verdict(self.fallback_names(blob, 1))
                self.assertEqual(mine, other, "the refusal is reported differently")
                self.assertIn(reason, mine[2])

    def test_printable_non_ascii_is_kept_not_laundered(self):
        # type: () -> None
        blob = b"caf\xc3\xa9\x00"
        names = self.FB.FallbackResource._read_material_names(blob, 0, len(blob), 1)
        self.assertEqual(names, ["caf\u00e9"])
        self.assertNotIn("\ufffd", names[0], "U+FFFD survived the fallback decode")

    def test_an_invalid_byte_is_refused_not_replaced(self):
        # type: () -> None
        blob = b"caf\xffe\x00"
        with self.assertRaises(self.FB.AtreeFormatError) as caught:
            self.FB.FallbackResource._read_material_names(blob, 0, len(blob), 1)
        self.assertIn("not valid UTF-8", str(caught.exception))
        self.assertNotIn("\ufffd", str(caught.exception))

    # -- the fixed width string fields ---------------------------------------

    def test_the_header_carries_no_builder_version_field(self):
        # type: () -> None
        """Format 4 deleted ``builder_version`` (docs/FORMAT.md 2.1 removed fields).

        The v3 header kept a ``char[64]`` at offset 32; the v4 header has no such slot,
        which is one of the reasons it is 168 bytes instead of 188. Asserting the
        absence is what keeps the two parity tests below honest about the field they
        cover: they now exercise the decoding rule, not a name the file stores.
        """
        self.assertNotIn("builder_version", C.HEADER_DTYPE.names)
        self.assertEqual(C.HEADER_SIZE, 168)
        header = C.parse_header(Path(self.path).read_bytes()[: C.HEADER_SIZE])
        self.assertNotIn("builder_version", header.to_dict())
        self.assertIsNone(getattr(header, "builder_version", None))

    def test_a_fixed_width_name_is_decided_the_same_way(self):
        # type: () -> None
        """Same bytes in, same verdict out, on the string rule format 4 actually ships.

        The corpus below used to go through ``container._decode_cstring``, whose only
        caller was the header's ``char[64] builder_version``. Format 4 deleted that field
        (docs/FORMAT.md 2.1) and the helper went with it, while the fallback still carries
        the now uncalled mirror (cli/_fallback.py:456 says so in its own docstring, and
        dev6 has it on the cleanup list). The surviving fixed width strings are the
        material names, decoded by ``_material_name``: strict UTF-8, then no control
        characters, printable non ASCII kept, U+FFFD never produced. The padding, NUL and
        newline entries stay because they are still the interesting refusals.
        """
        self.assertFalse(
            hasattr(C, "_decode_cstring"), "the helper went out with its header field"
        )
        fields = (
            b"ARP AssemblyTree Builder 2.0.0",
            b"set\x00and padded padding padding",
            b"caf\xc3\xa9\x00padding",
            b"line1\nline2\x00padding",
            b"\xff\xfe\x00padding",
            b"\x00" * 8,
            b"",
        )
        for field in fields:
            with self.subTest(field=repr(field)):
                mine = self.verdict(lambda f=field: C._material_name(f, 0))
                other = self.verdict(lambda f=field: self.FB._material_name(f, 0))
                self.assertEqual(mine[0], other[0], "readers disagree on accept or refuse")
                self.assertEqual(mine[1], other[1], "the two readers raise different types")
                if mine[0] == "ok":
                    self.assertEqual(mine[1], other[1])
                    self.assertNotIn("\ufffd", mine[1])
                    self.assertFalse(
                        [ch for ch in mine[1] if ord(ch) < 0x20 or ord(ch) == 0x7F],
                        "a control character survived: %r" % (mine[1],),
                    )
                else:
                    self.assertNotIn("\ufffd", mine[2], "the refusal text was laundered")
                    self.assertNotIn("\ufffd", other[2], "the oracle's refusal was laundered")

    def test_a_name_field_cannot_put_replacement_text_into_the_envelope(self):
        # type: () -> None
        """The regression: a string field once reached the envelope as U+FFFD.

        ``summary()["builder_version"]`` was the reachable case and format 4 has no such
        field (docs/FORMAT.md 2.1), so the probe runs against the string field v4 does
        carry. The claim itself is unchanged: bytes that cannot be decoded are refused by
        both readers, and the refusal text carries no replacement character.
        """
        field = b"builder \xc3\xa9\xff\n\tv1"
        self.assertIn("\ufffd", field.decode("ascii", "replace"))
        for name, reader in (("core", C._material_name), ("fallback", self.FB._material_name)):
            with self.subTest(reader=name):
                verdict = self.verdict(lambda r=reader: r(field, 0))
                self.assertEqual(verdict[0], "refused", "%s accepted %r" % (name, field))
                self.assertNotIn("\ufffd", verdict[2], "replacement text survived")
                self.assert_one_line_ascii(verdict[2])

    def test_a_fallback_error_message_cannot_break_the_envelope(self):
        # type: () -> None
        """The third site of the same class: the oracle's error text had no sanitizer."""
        loud = self.FB.AtreeIoError("no such file: /tmp/caf\u00e9\n\tand more")
        # single_line_ascii drops every byte outside printable ASCII, so the accent goes
        # away rather than becoming U+FFFD. That is what production does (core/errors.py
        # :12-26) and it is why an err line can be pasted into a JSON envelope.
        self.assertEqual(str(loud), "no such file: /tmp/caf and more")
        self.assertNotIn("\ufffd", str(loud))
        message = "no such file: /tmp/caf\u00e9\n\tand more"
        self.assertEqual(str(loud), str(AtreeIoError(message)), "the two readers report a path differently")
        self.assert_one_line_ascii(str(loud))
        self.assertEqual(type(loud).__name__, "AtreeIoError")
        self.assertTrue(issubclass(self.FB.AtreeFormatError, Exception))

    # -- through real containers ---------------------------------------------

    def test_both_readers_decide_a_poisoned_name_blob_the_same_way(self):
        # type: () -> None
        fallback_resource = self.FB.FallbackResource
        cases = (
            ("clean", None),
            ("accent", lambda blob: blob.__setitem__(slice(0, 3), b"M\xc3\xa9")),
            ("invalid byte", lambda blob: blob.__setitem__(0, 0xFF)),
            ("newline", lambda blob: blob.__setitem__(0, 0x0A)),
            ("lost terminator", lambda blob: blob.__setitem__(slice(0, 34), b"x" * 34)),
        )
        for label, mutate in cases:
            with self.subTest(label=label):
                path = self.write_case(mutate) if mutate else self.path
                mine = self.verdict(lambda p=path: AtreeResource.load(p).material_names)
                other = self.verdict(lambda p=path: fallback_resource.load(p).material_names)
                self.assertEqual(
                    mine[0], other[0], "%s: readers disagree on accept or refuse" % label
                )
                if mine[0] == "ok":
                    self.assertEqual(mine[1], other[1], "%s: the decoded names differ" % label)
                    self.assertNotIn("\ufffd", "".join(other[1]))
                else:
                    self.assertEqual(mine[1], other[1], "%s: exception types differ" % label)
                    self.assert_one_line_ascii(other[2])

    def test_the_clean_container_reports_the_names_the_file_holds(self):
        # type: () -> None
        self.assertEqual(self.clean_names, self.FB.FallbackResource.load(self.path).material_names)
        self.assertEqual(self.clean_names, AtreeResource.load(self.path).material_names)
        self.assertEqual(3, self.num_materials)

    # -- through the CLI envelope --------------------------------------------

    def test_the_cli_refuses_the_same_asset_on_both_backends(self):
        # type: () -> None
        """Outside in: the err line is the same text whichever reader served the load."""
        from atreeviewer.cli import controller as cli_controller

        path = self.write_case(lambda blob: blob.__setitem__(0, 0xFF))
        plain = cli_controller.HeadlessController(stub_renderer=True)
        try:
            core_error = self.verdict(lambda: plain.load(path))
        finally:
            plain.dispose()
        self.assertEqual(core_error[0], "refused")
        # The fallback is reached only when the core reader cannot be resolved, which is
        # what hiding the collaborator role reproduces (test_static_rules.py:974).
        original = cli_controller._optional
        degraded = cli_controller.HeadlessController(stub_renderer=True, fallback_reader=True)

        def hidden(role, _original=original):
            # type: (str) -> object
            return None if role == "resource" else _original(role)

        cli_controller._optional = hidden
        try:
            fallback_error = self.verdict(lambda: degraded.load(path))
            served_by = degraded.resource_backend
            left = degraded.resource
        finally:
            cli_controller._optional = original
            degraded.dispose()
        self.assertEqual(left, None, "a refused load must not leave a resource behind")
        self.assertEqual(served_by, "atreeviewer.cli._fallback", "the fallback never served it")
        self.assertEqual(fallback_error, core_error, "the two backends answer differently")
        self.assertIn("AtreeFormatError: material 0 name is not valid UTF-8", core_error[2])
        self.assert_one_line_ascii(core_error[2])


@unittest.skipUnless(assets_ready(), "test assets are not present")
class HierarchyReferenceTest(unittest.TestCase):
    """Node references are either the absent marker or a real row, never a guess."""

    @staticmethod
    def build(res, poison=None):
        # type: (AtreeResource, object) -> object
        nodes = res.nodes.copy()
        representations = rep_rows(res).copy()
        if poison is not None:
            poison(nodes, representations)
        return HierarchyIndex(
            nodes, representations, res.instances.copy(), voxel_ids(res).copy()
        )

    def test_dangling_mesh_reference_is_refused(self):
        # type: () -> None
        res = loaded("D")
        leaf = int(np.flatnonzero(res.hierarchy.leaf_mask)[0])
        past = facade(res, "representation_count")() + 7

        def poison(nodes, representations):
            # type: (np.ndarray, np.ndarray) -> None
            nodes[NODE_MESH_FIELD][leaf] = past

        with self.assertRaises(AtreeFormatError) as caught:
            self.build(res, poison)
        text = str(caught.exception)
        self.assertIn("references mesh representation %d, past the representation count" % past, text)
        self.assertNotIn("\n", text)

    def test_absent_mesh_reference_stays_legal(self):
        # type: () -> None
        """The absent marker means "this node owns no mesh", it is not an error.

        Only one leaf is poisoned in the other cases because a mesh representation can be
        shared by several instances, so its owner survives. Here every leaf drops its
        mesh, which is the state where the marker must be accepted.
        """
        res = loaded("D")
        leaves = np.flatnonzero(res.hierarchy.leaf_mask)
        mesh = [c for c in range(facade(res, "representation_count")()) if not facade(res, "is_voxel_representation")(c)]

        def poison(nodes, representations):
            # type: (np.ndarray, np.ndarray) -> None
            nodes[NODE_MESH_FIELD][leaves] = K_INVALID_INDEX

        index = self.build(res, poison)
        for representation in mesh:
            self.assertEqual(int(index_column(index, "representation_space")[representation]), -1, representation)
            self.assertEqual(int(index_column(index, "representation_owner_node")[representation]), -1, representation)
        for representation in range(facade(res, "representation_count")()):
            if facade(res, "is_voxel_representation")(representation):
                self.assertEqual(
                    int(index_column(index, "representation_space")[representation]),
                    int(index_column(res.hierarchy, "representation_space")[representation]),
                    representation,
                )

    def test_dangling_instance_reference_is_refused(self):
        # type: () -> None
        res = loaded("D")
        leaf = int(np.flatnonzero(res.hierarchy.leaf_mask)[0])
        past = res.instance_count() + 3

        def poison(nodes, representations):
            # type: (np.ndarray, np.ndarray) -> None
            nodes["instance_index"][leaf] = past

        with self.assertRaises(AtreeFormatError) as caught:
            self.build(res, poison)
        self.assertIn("past the instance count", str(caught.exception))

    def test_absent_instance_reference_becomes_minus_one(self):
        # type: () -> None
        # The marker must not survive as a huge positive index: every owner lookup
        # tests for a negative value, so a leaked marker reads as a valid instance.
        res = loaded("D")
        leaf = int(np.flatnonzero(res.hierarchy.leaf_mask)[0])
        representation_index = int(res.nodes[NODE_MESH_FIELD][leaf])

        def poison(nodes, representations):
            # type: (np.ndarray, np.ndarray) -> None
            nodes["instance_index"][leaf] = K_INVALID_INDEX

        index = self.build(res, poison)
        # Format 4 removed the source index from PackedInstance, so the owner instance is
        # the only ownership column the index builds; the retired per-row source column has
        # no successor to assert about (NAMING B07/B20 delete it with no replacement).
        self.assertEqual(int(index.representation_owner_instance[representation_index]), -1)
        self.assertEqual(int(index_column(index, "representation_space")[representation_index]), 0)

    def test_a_clean_copy_still_builds_the_same_space_table(self):
        # type: () -> None
        res = loaded("D")
        index = self.build(res)
        np.testing.assert_array_equal(index_column(index, "representation_space"), index_column(res.hierarchy, "representation_space"))
        np.testing.assert_array_equal(
            index.representation_owner_instance, res.hierarchy.representation_owner_instance
        )


def projection_node_table(edges, lod_error=None):
    # type: (Sequence[Sequence[int]], Optional[float]) -> np.ndarray
    """A standalone node table from ``edges[node] = (child0, child1)``.

    ``-1`` means the container's absent marker. The tables are built by hand, not
    read out of an asset, so the tree shapes the shipped assets never show -- no
    nodes, one node, a chain two hundred deep, a forest, a table that is not in
    preorder -- are all reachable here without inventing a file, which is what
    contract 10.23 asks for: a gate needs a deterministic input.
    """
    nodes = np.zeros(len(edges), dtype=C.NODE_DTYPE)
    nodes["child0"] = K_INVALID_INDEX
    nodes["child1"] = K_INVALID_INDEX
    nodes["instance_index"] = K_INVALID_INDEX
    nodes[NODE_MESH_FIELD] = K_INVALID_INDEX
    for node, pair in enumerate(edges):
        for field, value in zip(("child0", "child1"), pair):
            if int(value) >= 0:
                nodes[field][node] = int(value)
    if lod_error is not None:
        nodes["lod_error"] = float(lod_error)
    return nodes


def projection_representation_table(triangles=(), voxels=(), bricks=(), errors=()):
    # type: (Sequence[int], Sequence[int], Sequence[int], Sequence[float]) -> np.ndarray
    """A representation table with ``len(triangles)`` mesh rows then ``len(voxels)`` voxel rows.

    Element counts are the only fields the projection reads, so the table stays
    small and every expected number below is one the test itself wrote.
    """
    rows = len(triangles) + len(voxels)
    representations = np.zeros(rows, dtype=REPRESENTATION_DTYPE)
    if rows == 0:
        return representations
    representations["num_tris"][: len(triangles)] = list(triangles)
    representations["type"][len(triangles) :] = REPRESENTATION_TYPE_VOXEL
    representations["num_voxels"][len(triangles) :] = list(voxels)
    representations["num_bricks"][len(triangles) :] = list(bricks)
    representations["lod_error"][len(triangles) :] = list(errors)
    return representations


def dfs_reference(nodes):
    # type: (np.ndarray) -> dict
    """Recursive preorder, as an oracle that shares no code with the projection.

    Walks the child links the way ``docs/FORMAT.md`` describes them and returns
    plain Python lists, so a vectorized mistake in ``HierarchyProjection`` cannot
    hide behind an identically vectorized expectation.
    """
    child0 = nodes["child0"]
    child1 = nodes["child1"]
    count = int(nodes.shape[0])
    named = np.zeros(count, dtype=bool)
    for field in ("child0", "child1"):
        values = nodes[field]
        for node, value in enumerate(values):
            if int(value) != int(K_INVALID_INDEX):
                named[int(value)] = True
    order = []  # type: list
    depth = []  # type: list
    parent = []  # type: list
    children = []  # type: list

    def walk(node, level, coming_from):
        # type: (int, int, int) -> int
        row = len(order)
        order.append(node)
        depth.append(level)
        parent.append(int(K_INVALID_INDEX) if coming_from < 0 else coming_from)
        rows = []
        children.append(rows)
        for value in (int(child0[node]), int(child1[node])):
            if value != int(K_INVALID_INDEX):
                rows.append(walk(value, level + 1, row))
        return row

    for node in range(count):
        if not named[node]:
            walk(node, 0, -1)
    size = [0] * len(order)
    for row in range(len(order) - 1, -1, -1):
        size[row] = 1 + sum(size[child] for child in children[row])
    return {
        "node_at_row": order,
        "depth": depth,
        "parent_row": parent,
        "children": children,
        "subtree_size": size,
    }


class HierarchyProjectionShapeTest(unittest.TestCase):
    """Tree shapes the shipped assets do not contain, built as bare arrays.

    ``HierarchyProjection`` is a pure function of ``nodes``, ``representations`` and
    ``voxel_representation_indices``, so these cases need no file: the empty table, the
    one node table, a chain, a breadth first stored complete binary tree and every
    refusal path are all reachable from a node table written here, which is what
    makes the refusals deterministic inputs rather than comments.
    """

    EMPTY_BUILDER_REPRESENTATIONS = None  # type: object

    def build(self, edges, representations=None, voxel_representation_indices=None, lod=None):
        # type: (Sequence[Sequence[int]], Optional[np.ndarray], Optional[np.ndarray], Optional[float]) -> object
        nodes = projection_node_table(edges, lod)
        if representations is None:
            representations = projection_representation_table()
        return HierarchyProjection(nodes, representations, voxel_representation_indices)

    def assert_all_slots_set(self, proj):
        # type: (object) -> None
        """Every documented array exists, so a partial build cannot leak through."""
        missing = []
        for name in HierarchyProjection.__slots__:
            try:
                getattr(proj, name)
            except AttributeError:
                missing.append(name)
        self.assertEqual(missing, [])

    def test_empty_table_projects_zero_rows(self):
        # type: () -> None
        proj = self.build([])
        self.assert_all_slots_set(proj)
        self.assertEqual(proj.row_count, 0)
        self.assertEqual(proj.max_depth, -1)
        self.assertEqual(proj.root_rows.size, 0)
        for name in (
            "node_at_row",
            "row_of_node",
            "depth",
            "parent_row",
            "child_rows",
            "subtree_size",
            "rep_index",
            "rep_kind",
            "reps_own",
            "triangles_own",
            "voxels_own",
            "elements_own",
            "reps_subtree",
            "triangles_subtree",
            "voxels_subtree",
            "elements_subtree",
        ):
            # column_name reads the same slot whatever the build spells it (A28, A30,
            # A31); the name in the table is the format 4 spelling the freeze is for.
            self.assertEqual(getattr(proj, column_name(proj, name)).shape, (0,), name)
        # A CSR of an empty tree still has its one boundary, so a caller that reads
        # child_indptr[row + 1] for row 0 would be out of range and notice.
        self.assertEqual(proj.child_indptr.tolist(), [0])
        self.assertFalse(bool(proj.leaf.any()) or bool(proj.interior.any()))
        with self.assertRaises(AtreeFormatError):
            proj.subtree_rows(0)
        with self.assertRaises(AtreeFormatError):
            proj.children(-1)

    def test_empty_table_keeps_the_representation_arrays(self):
        # type: () -> None
        representations = projection_representation_table(triangles=[7], voxels=[11], bricks=[3], errors=[0.5])
        proj = self.build([], representations=representations)
        self.assertEqual(proj.row_count, 0)
        # the mesh row keeps its triangle count and the voxel row's unused field is
        # zero, exactly as docs/FORMAT.md says the unused payload of a representation is.
        self.assertEqual(column(proj, "representation_triangles").tolist(), [7, 0])
        self.assertEqual(column(proj, "representation_voxels").tolist(), [0, 11])
        self.assertEqual(column(proj, "representation_bricks").tolist(), [0, 3])
        self.assertEqual(column(proj, "representation_elements").tolist(), [7, 3])
        self.assertEqual(column(proj, "representation_is_voxel").tolist(), [False, True])

    def test_single_node_table(self):
        # type: () -> None
        representations = projection_representation_table(triangles=[12])
        nodes = projection_node_table([(-1, -1)])
        nodes[NODE_MESH_FIELD][0] = 0
        proj = HierarchyProjection(nodes, representations)
        self.assert_all_slots_set(proj)
        self.assertEqual(proj.row_count, 1)
        self.assertEqual(proj.max_depth, 0)
        self.assertEqual(proj.root_rows.tolist(), [0])
        self.assertEqual(proj.node_at_row.tolist(), [0])
        self.assertEqual(proj.row_of_node.tolist(), [0])
        self.assertEqual(proj.depth.tolist(), [0])
        # The root has no parent, and the answer is the sentinel, never node 0.
        self.assertEqual(int(proj.parent_row[0]), int(K_INVALID_INDEX))
        self.assertTrue(bool(proj.leaf[0]))
        self.assertFalse(bool(proj.interior[0]))
        self.assertEqual(proj.children(0).size, 0)
        self.assertEqual(proj.subtree_rows(0), (0, 1))
        self.assertEqual(proj.descendants(0).tolist(), [0])
        self.assertEqual(proj.ancestors(0).tolist(), [])
        self.assertEqual(int(column(proj, "rep_index")[0]), 0)
        self.assertEqual(proj.rep_kind_name(0), "mesh")
        self.assertEqual(column(proj, "reps_own").tolist(), [1])
        self.assertEqual(proj.triangles_own.tolist(), [12])
        self.assertEqual(proj.voxels_own.tolist(), [0])
        self.assertEqual(proj.elements_own.tolist(), [12])
        self.assertEqual(proj.triangles_subtree.tolist(), [12])

    def test_lone_node_without_geometry_has_no_representative(self):
        # type: () -> None
        proj = self.build([(-1, -1)])
        self.assertEqual(int(column(proj, "rep_index")[0]), int(K_INVALID_INDEX))
        self.assertEqual(int(proj.rep_kind[0]), int(REP_NONE))
        self.assertIsNone(proj.rep_kind_name(0))
        self.assertEqual(column(proj, "reps_own").tolist(), [0])
        self.assertEqual(proj.elements_own.tolist(), [0])

    def test_deep_chain_rows_depth_and_rollups(self):
        # type: () -> None
        count = 200
        edges = [(i + 1, -1) if i + 1 < count else (-1, -1) for i in range(count)]
        proj = self.build(edges)
        self.assert_all_slots_set(proj)
        self.assertEqual(proj.row_count, count)
        # A chain is already in preorder, so rows equal node ids.
        self.assertEqual(proj.node_at_row.tolist(), list(range(count)))
        self.assertEqual(proj.depth.tolist(), list(range(count)))
        self.assertEqual(proj.max_depth, count - 1)
        self.assertEqual(proj.subtree_size.tolist(), [count - i for i in range(count)])
        self.assertEqual(proj.parent_row[1:].tolist(), list(range(count - 1)))
        self.assertEqual(int(proj.parent_row[0]), int(K_INVALID_INDEX))
        self.assertEqual(proj.leaf[-1].item(), True)
        self.assertEqual(int(proj.leaf[:-1].sum()), 0)
        self.assertEqual(proj.descendants(count - 1).tolist(), [count - 1])
        self.assertEqual(proj.ancestors(count - 1).tolist(), list(range(count - 2, -1, -1)))
        ones = np.ones(count, dtype=np.int64)
        np.testing.assert_array_equal(proj.subtree_rollup(ones), proj.subtree_size)

    def test_wide_complete_binary_tree_stored_breadth_first(self):
        # type: () -> None
        """The stored order is level order here, so DFS rows must be a permutation.

        This is the case a "rows are just node ids" shortcut gets wrong: in a
        breadth first table the children of node ``i`` are ``2i + 1`` and ``2i + 2``,
        and the preorder of a 31 node tree starts 0, 1, 3, 7, 15, 16, 8, ...
        """
        height = 5
        count = (1 << height) - 1
        edges = []
        for node in range(count):
            left = 2 * node + 1
            right = 2 * node + 2
            edges.append(
                (
                    left if left < count else -1,
                    right if right < count else -1,
                )
            )
        proj = self.build(edges)
        ref = dfs_reference(projection_node_table(edges))
        self.assertEqual(proj.node_at_row.tolist(), ref["node_at_row"])
        self.assertEqual(proj.depth.tolist(), ref["depth"])
        self.assertEqual(proj.parent_row.tolist(), ref["parent_row"])
        self.assertEqual(proj.subtree_size.tolist(), ref["subtree_size"])
        self.assertEqual(proj.max_depth, height - 1)
        self.assertEqual(proj.node_at_row[1].item(), 1)
        self.assertEqual(int(proj.node_at_row[2]), 3)
        self.assertEqual(proj.row_of_node[3].item(), 2)
        # The left subtree of the root holds 15 nodes, so the right child lands on
        # row 16 rather than on the stored index 2.
        self.assertEqual(proj.children(0).tolist(), [1, 16])
        self.assertEqual(int(proj.subtree_size[1]), 15)
        # row 2 is stored node 3, the left child of node 1, and its subtree is
        # seven nodes deep; row 16 is stored node 2 with its own fifteen.
        self.assertEqual(int(proj.subtree_size[2]), 7)
        self.assertEqual(int(proj.node_at_row[16]), 2)
        self.assertEqual(int(proj.subtree_size[16]), 15)
        # A complete tree of height 5 has 16 leaves and the subtree of the root is
        # the whole table.
        self.assertEqual(int(proj.leaf.sum()), 16)
        self.assertEqual(proj.subtree_rows(0), (0, count))
        np.testing.assert_array_equal(
            proj.subtree_rollup(np.arange(count, dtype=np.int64)),
            [
                sum(
                    range(row, row + int(proj.subtree_size[row]))
                )
                for row in range(count)
            ],
        )
        for row in range(count):
            stop = row + int(proj.subtree_size[row])
            self.assertEqual(proj.descendants(row).tolist(), list(range(row, stop)))
            self.assertEqual(
                [int(proj.node_at_row[r]) for r in proj.descendants(row)],
                ref["node_at_row"][row:stop],
            )

    def test_children_are_csr_over_rows(self):
        # type: () -> None
        edges = [(1, 2), (-1, -1), (3, -1), (-1, -1)]
        proj = self.build(edges)
        self.assertEqual(proj.child_indptr.tolist(), [0, 2, 2, 3, 3])
        self.assertEqual(proj.child_rows.tolist(), [1, 2, 3])
        self.assertEqual(proj.children(0).tolist(), [1, 2])
        self.assertEqual(proj.children(2).tolist(), [3])
        # The CSR counts every non root exactly once.
        self.assertEqual(int(proj.child_indptr[-1]), proj.row_count - proj.root_rows.size)
        for row in range(proj.row_count):
            for child in proj.children(row):
                self.assertEqual(int(proj.parent_row[int(child)]), row)
                self.assertEqual(int(proj.depth[int(child)]), int(proj.depth[row]) + 1)

    def test_second_child_alone_is_refused(self):
        # type: () -> None
        """``child1`` without ``child0`` contradicts the leaf rule in FORMAT.md."""
        with self.assertRaises(AtreeFormatError) as caught:
            self.build([(-1, 1), (-1, -1)])
        text = str(caught.exception)
        self.assertIn("names child1", text)
        self.assertIn("child0 == 0xFFFFFFFF", text)
        self.assertNotIn("\n", text)

    def test_child_outside_the_table_is_refused(self):
        # type: () -> None
        with self.assertRaises(AtreeFormatError) as caught:
            self.build([(9, -1), (-1, -1)])
        self.assertIn("outside the node array of 2 nodes", str(caught.exception))

    def test_two_parents_are_refused(self):
        # type: () -> None
        with self.assertRaises(AtreeFormatError) as caught:
            self.build([(2, -1), (2, -1), (-1, -1)])
        text = str(caught.exception)
        self.assertIn("node 2 is named as a child by 2 nodes", text)
        self.assertIn("is not a tree", text)

    def test_same_child_in_both_slots_is_refused(self):
        # type: () -> None
        with self.assertRaises(AtreeFormatError) as caught:
            self.build([(1, 1), (-1, -1)])
        self.assertIn("node 1 is named as a child by 2 nodes", str(caught.exception))

    def test_self_child_is_refused(self):
        # type: () -> None
        with self.assertRaises(AtreeFormatError) as caught:
            self.build([(0, -1)])
        self.assertIn("names itself as its own child", str(caught.exception))

    def test_two_node_cycle_is_refused_as_having_no_root(self):
        # type: () -> None
        with self.assertRaises(AtreeFormatError) as caught:
            self.build([(1, -1), (0, -1)])
        self.assertIn("has no root", str(caught.exception))

    def test_cycle_reaches_no_row_and_is_refused_as_unreachable(self):
        # type: () -> None
        """A root exists, so the cycle is only caught by the reachability sweep."""
        with self.assertRaises(AtreeFormatError) as caught:
            self.build([(-1, -1), (2, -1), (1, -1)])
        text = str(caught.exception)
        self.assertIn("2 node(s) are not reachable from any root", text)
        self.assertNotIn("\n", text)

    def test_forest_orders_roots_by_node_id(self):
        # type: () -> None
        edges = [(-1, -1), (2, -1), (-1, -1), (4, -1), (-1, -1)]
        proj = self.build(edges)
        ref = dfs_reference(projection_node_table(edges))
        self.assertEqual(proj.node_at_row.tolist(), ref["node_at_row"])
        self.assertEqual(proj.depth.tolist(), ref["depth"])
        self.assertEqual(proj.parent_row.tolist(), ref["parent_row"])
        self.assertEqual(proj.root_rows.tolist(), [0, 1, 3])
        self.assertEqual(proj.subtree_size.tolist(), [1, 2, 1, 2, 1])
        self.assertEqual(int(proj.parent_row[0]), int(K_INVALID_INDEX))
        self.assertEqual(int(proj.parent_row[3]), int(K_INVALID_INDEX))

    def test_non_preorder_stored_order_still_projects(self):
        # type: () -> None
        """Node 5 is a root, so stored order cannot be trusted as row order."""
        nodes = projection_node_table([(-1, -1)] * 6)
        nodes["child0"][5] = 3
        nodes["child0"][3] = 1
        nodes["child0"][4] = 2
        proj = HierarchyProjection(nodes, projection_representation_table())
        self.assertEqual(proj.node_at_row.tolist(), [0, 4, 2, 5, 3, 1])
        self.assertEqual(proj.depth.tolist(), [0, 0, 1, 0, 1, 2])
        self.assertEqual(proj.row_of_node.tolist(), [0, 5, 2, 4, 1, 3])
        self.assertEqual(proj.subtree_size.tolist(), [1, 2, 1, 3, 2, 1])
        self.assertEqual(proj.root_rows.tolist(), [0, 1, 3])
        self.assertEqual(
            [int(p) for p in proj.parent_row],
            [int(K_INVALID_INDEX), int(K_INVALID_INDEX), 1, int(K_INVALID_INDEX), 3, 4],
        )
        self.assertEqual(proj.subtree_rows(3), (3, 6))
        self.assertEqual(proj.children(3).tolist(), [4])
        self.assertEqual(proj.children(4).tolist(), [5])
        self.assertEqual(proj.children(1).tolist(), [2])
        ref = dfs_reference(nodes)
        self.assertEqual(proj.node_at_row.tolist(), ref["node_at_row"])
        self.assertEqual(proj.subtree_size.tolist(), ref["subtree_size"])
        self.assertEqual(proj.child_indptr.tolist(), [0, 0, 1, 1, 2, 3, 3])

    def test_voxels_levels_pick_the_representative(self):
        # type: () -> None
        """Interior nodes pick the coarsest level, leaves the finest, owners the mesh.

        Every pick above the tie group is named by ``lod_error`` (docs/CONTRACT.md
        10.79 and 10.80); none of them is a slot read off the end of a span, which is
        the shape 10.81 bans. The tie group was dev1's region in that wave: at 33abbc1
        the last assertion of this case was the stale half, pinned to the retired
        "finest keeps the last stored" reading, and it went green when the ruling
        landed. Ruling 10.80 makes the tie-break the same at both ends -- the smallest
        LOD index, i.e. the earliest stored entry -- which is what the tie block at the
        end of this case now pins: node 0's span {3,1} answers 3 and node 1's span
        {0,2} answers 0, both as representation ids, never as positions in the list.
        """
        # 0 is interior with children 1 and 2; 1 is interior with child 3; 2 and 3 are
        # leaves. The voxel spans are set below, after the tables exist.
        edges = [(1, 2), (3, -1), (-1, -1), (-1, -1)]
        representations = projection_representation_table(
            triangles=[5], voxels=[8, 9, 10, 11, 12, 13], bricks=[1, 1, 1, 1, 1, 1],
            errors=[4.0, 1.0, 3.0, 2.0, 0.5, 0.25],
        )
        # mesh is representation 0, voxels are representations 1..6.
        nodes = projection_node_table(edges)
        nodes["voxel_index_offset"][0] = 0
        nodes["voxel_index_count"][0] = 2
        nodes["voxel_index_offset"][1] = 2
        nodes["voxel_index_count"][1] = 2
        nodes["voxel_index_offset"][3] = 4
        nodes["voxel_index_count"][3] = 2
        nodes[NODE_MESH_FIELD][2] = 0
        nodes[NODE_MESH_FIELD][3] = 0
        vci = np.asarray([1, 2, 3, 4, 5, 6], dtype=np.uint32)
        proj = HierarchyProjection(nodes, representations, vci)
        self.assert_all_slots_set(proj)
        # interior node 0 gets the coarsest of its stored levels, representation 1 (err 4).
        self.assertEqual(int(column(proj, "rep_index")[0]), 1)
        self.assertEqual(proj.rep_kind_name(0), "voxel")
        # row 1 is interior node 1, whose span vci[2:4] is rows 3 and 4, errors 3.0 and
        # 2.0 -> the coarsest is row 3.
        self.assertEqual(int(column(proj, "rep_index")[1]), 3)
        # row 2 is leaf node 3 with a mesh -> the mesh wins.
        self.assertEqual(int(column(proj, "rep_index")[2]), 0)
        self.assertEqual(proj.rep_kind_name(2), "mesh")
        # row 3 is leaf node 2 with only a mesh.
        self.assertEqual(int(column(proj, "rep_index")[3]), 0)
        # rows: 0 -> node 0, 1 -> node 1, 2 -> node 3, 3 -> node 2, because 1's
        # subtree contains 3.
        self.assertEqual(proj.node_at_row.tolist(), [0, 1, 3, 2])
        # Tie break: both ends take the earliest stored entry of an equal error run, and the
        # answer is a representation id, never the row's position.  The ids are listed out of
        # row order on purpose: vci [3, 1, 0, 2] gives node 0 (interior, so its coarsest end)
        # the span 3 then 1, and node 1 (a leaf, so its finest end) the span 0 then 2.
        tie = projection_representation_table(
            voxels=[1] * 4, bricks=[1] * 4, errors=[2.0] * 4
        )
        tie_nodes = projection_node_table([(-1, -1), (-1, -1)])
        tie_nodes["voxel_index_offset"][0], tie_nodes["voxel_index_count"][0] = 0, 2
        tie_nodes["voxel_index_offset"][1], tie_nodes["voxel_index_count"][1] = 2, 2
        tie_nodes["child0"][0] = 1
        proj = HierarchyProjection(
            tie_nodes, tie, np.asarray([3, 1, 0, 2], dtype=np.uint32)
        )
        self.assertEqual([int(v) for v in column(proj, "rep_index")[:2]], [3, 0])

    def test_leaf_with_only_a_mesh_and_only_voxels_are_distinguished(self):
        # type: () -> None
        edges = [(-1, -1), (-1, -1)]
        representations = projection_representation_table(triangles=[6], voxels=[7], bricks=[2], errors=[0.5])
        nodes = projection_node_table(edges)
        nodes[NODE_MESH_FIELD][0] = 0
        nodes["voxel_index_offset"][1] = 0
        nodes["voxel_index_count"][1] = 1
        proj = HierarchyProjection(nodes, representations, np.asarray([1], dtype=np.uint32))
        self.assertEqual(proj.rep_kind.tolist(), [REP_MESH, REP_VOXEL])
        self.assertEqual(proj.triangles_own.tolist(), [6, 0])
        self.assertEqual(proj.voxels_own.tolist(), [0, 7])
        self.assertEqual(proj.elements_own.tolist(), [6, 2])
        self.assertEqual(column(proj, "reps_own").tolist(), [1, 1])

    def test_voxel_range_outside_the_index_array_is_refused(self):
        # type: () -> None
        nodes = projection_node_table([(-1, -1)])
        nodes["voxel_index_offset"][0] = 1
        nodes["voxel_index_count"][0] = 2
        with self.assertRaises(AtreeFormatError) as caught:
            HierarchyProjection(nodes, projection_representation_table(), np.asarray([3], dtype=np.uint32))
        self.assertIn("outside the voxel representation index array", str(caught.exception))

    def test_representation_reference_past_the_representation_table_is_refused(self):
        # type: () -> None
        nodes = projection_node_table([(-1, -1)])
        nodes[NODE_MESH_FIELD][0] = 4
        with self.assertRaises(AtreeFormatError) as caught:
            HierarchyProjection(nodes, projection_representation_table(triangles=[1]))
        self.assertIn("names mesh representation 4, past the representation table", str(caught.exception))

        vox_nodes = projection_node_table([(-1, -1)])
        vox_nodes["voxel_index_count"][0] = 1
        with self.assertRaises(AtreeFormatError) as caught:
            HierarchyProjection(
                vox_nodes,
                projection_representation_table(voxels=[1], bricks=[1], errors=[0.5]),
                np.asarray([7], dtype=np.uint32),
            )
        self.assertIn("past the representation table of 1 rows", str(caught.exception))

    def test_a_two_dimensional_node_table_is_refused(self):
        # type: () -> None
        nodes = projection_node_table([(-1, -1), (-1, -1)])
        with self.assertRaises(AtreeFormatError) as caught:
            HierarchyProjection(np.stack((nodes, nodes)), projection_representation_table())
        self.assertIn("needs a 1-D node array, got 2 dimensions", str(caught.exception))

    def test_rollup_rejects_a_vector_of_the_wrong_length(self):
        # type: () -> None
        proj = self.build([(1, -1), (-1, -1)])
        with self.assertRaises(AtreeFormatError) as caught:
            proj.subtree_rollup(np.zeros(5, dtype=np.int64))
        self.assertIn("expects 2 rows, got 5", str(caught.exception))

    def test_rollup_accepts_a_float_vector(self):
        # type: () -> None
        proj = self.build([(1, 2), (-1, -1), (-1, -1)])
        out = proj.subtree_rollup(np.asarray([1.5, 0.25, 0.5], dtype=np.float32))
        self.assertEqual(out.dtype, np.dtype(np.float64))
        self.assertAlmostEqual(float(out[0]), 2.25, places=6)
        self.assertAlmostEqual(float(out[1]), 0.25, places=6)

    def test_index_arrays_are_unsigned_and_use_the_container_sentinel(self):
        # type: () -> None
        proj = self.build([(1, -1), (-1, -1)])
        for name in (
            "node_at_row",
            "row_of_node",
            "depth",
            "parent_row",
            "child_indptr",
            "child_rows",
            "subtree_size",
            "rep_index",
            "root_rows",
        ):
            array = getattr(proj, column_name(proj, name))
            self.assertEqual(array.dtype, np.dtype(np.uint32), name)
        self.assertEqual(int(proj.parent_row[0]), int(K_INVALID_INDEX))
        self.assertEqual(int(proj.parent_row[1]), 0)
        for row in range(proj.row_count):
            if int(proj.parent_row[row]) != int(K_INVALID_INDEX):
                self.assertLess(int(proj.parent_row[row]), proj.row_count)
        self.assertEqual(proj.rep_kind.dtype, np.dtype(np.uint8))
        self.assertEqual(proj.leaf.dtype, np.dtype(bool))
        self.assertEqual(proj.triangles_own.dtype, np.dtype(np.int64))
        self.assertEqual(proj.elements_subtree.dtype, np.dtype(np.int64))

    def test_representative_constants_map_to_the_kind_names(self):
        # type: () -> None
        self.assertEqual(
            [REP_KIND_NAMES[REP_NONE], REP_KIND_NAMES[REP_VOXEL], REP_KIND_NAMES[REP_MESH]],
            [None, "voxel", "mesh"],
        )
        self.assertEqual((REP_NONE, REP_VOXEL, REP_MESH), (0, 1, 2))

    def test_row_accessors_refuse_rows_that_do_not_exist(self):
        # type: () -> None
        proj = self.build([(1, -1), (-1, -1)])
        for method in (
            proj.subtree_rows,
            proj.children,
            proj.descendants,
            proj.ancestors,
            proj.rep_kind_name,
        ):
            for row in (-1, 2, 9):
                with self.assertRaises(AtreeFormatError) as caught:
                    method(row)
                self.assertIn("row %d out of range 0..1" % row, str(caught.exception))
                self.assertNotIn("\n", str(caught.exception))

    def test_repr_names_the_shape(self):
        # type: () -> None
        proj = self.build([(1, -1), (-1, -1)])
        text = repr(proj)
        self.assertEqual(text, "HierarchyProjection(rows=2, max_depth=1, leaves=1)")
        self.assertTrue(all(ord(ch) <= 127 for ch in text))

    def test_no_voxel_index_array_still_projects(self):
        # type: () -> None
        """``voxel_representation_indices`` is optional, so a caller can project a subtree."""
        proj = self.build([(1, -1), (-1, -1)])
        self.assertEqual(proj.voxels_own.tolist(), [0, 0])
        self.assertEqual(column(proj, "reps_own").tolist(), [0, 0])
        self.assertEqual(int(column(proj, "rep_index")[0]), int(K_INVALID_INDEX))


def batch_and_sweep(res, label):
    # type: (AtreeResource, str) -> tuple
    """Return ``(batch_seconds, per_node_seconds)`` for one resource and log both.

    The per node half is the cost the projection exists to remove: ``node_summary``
    is the core layer's own per node row builder, the twin of the controller facade
    ``node_info`` the Hierarchy tab calls today. The batch half is the best of three
    cold builds, because a single sample of a sub millisecond call is mostly timer
    noise. Only the ratio is ever asserted (contract 10.31): the absolute
    milliseconds describe this machine, so they are recorded into the suite timers
    and reported, never gated.
    """
    batch = None
    for _ in range(3):
        res.invalidate_hierarchy_projection()
        start = time.perf_counter()
        proj = HierarchyProjection(res.nodes, rep_rows(res), voxel_ids(res))
        elapsed = time.perf_counter() - start
        batch = elapsed if batch is None else min(batch, elapsed)
    start = time.perf_counter()
    for node in range(res.node_count()):
        res.node_summary(node)
    per_node = time.perf_counter() - start
    _record("projection batch build (%s, %d rows)" % (label, proj.row_count), batch)
    _record("node_summary sweep (%s, %d calls)" % (label, res.node_count()), per_node)
    return batch, per_node


@unittest.skipUnless(assets_ready(), "test assets are not present")
class HierarchyProjectionAssetTest(unittest.TestCase):
    """The batch projection must agree with the per node API on real trees.

    Tier A is 2361 nodes deep 11, tier D 291, and both are checked row by row
    against ``node_summary`` and ``default_representation`` and against the
    independent recursive ``dfs_reference``. The cost half of the contract 10.23
    argument lives here too: one test proves the build makes no per node calls.
    """

    def test_row_order_is_the_dfs_preorder_of_the_shipped_assets(self):
        # type: () -> None
        for key in ("D", "C"):
            res = loaded(key)
            proj = res.hierarchy_projection()
            ref = dfs_reference(res.nodes)
            self.assertEqual(proj.node_at_row.tolist(), ref["node_at_row"], key)
            self.assertEqual(proj.depth.tolist(), ref["depth"], key)
            self.assertEqual(proj.parent_row.tolist(), ref["parent_row"], key)
            self.assertEqual(proj.subtree_size.tolist(), ref["subtree_size"], key)
            for row in range(proj.row_count):
                self.assertEqual(
                    [int(c) for c in proj.children(row)], ref["children"][row], key
                )
            # The payload is documented as preorder, so node ids and rows coincide
            # for the shipped files; that is a property of the asset, not of the
            # projection, and it is worth pinning because the UI assumes it.
            self.assertEqual(proj.row_of_node.tolist(), list(range(proj.row_count)), key)

    def test_every_row_matches_node_summary(self):
        # type: () -> None
        """The row arrays against the dict the CLI and inspector already publish.

        ``node_summary`` has no children key: it publishes ``child0`` and ``child1``
        as node ids with ``None`` for absent, which is the form the CSR here has to
        agree with after translating through ``node_at_row``.
        """
        res = loaded("D")
        proj = res.hierarchy_projection()
        self.assertEqual(proj.row_count, res.node_count())
        for row in range(proj.row_count):
            node = int(proj.node_at_row[row])
            info = res.node_summary(node)
            self.assertEqual(bool(info["leaf"]), bool(proj.leaf[row]), row)
            children = [int(c) for c in proj.children(row)]
            published = [
                int(res.node_children(node)[i])
                for i in range(len(res.node_children(node)))
            ]
            self.assertEqual(children, published, row)
            for field, value in (("child0", info["child0"]), ("child1", info["child1"])):
                stored = int(res.nodes[field][node])
                if stored == int(K_INVALID_INDEX):
                    self.assertIsNone(value, "%s row %d" % (field, row))
                else:
                    self.assertEqual(int(value), stored, "%s row %d" % (field, row))
            if row == 0:
                self.assertEqual(int(proj.parent_row[row]), int(K_INVALID_INDEX))
            self.assertEqual(
                int(column(proj, "reps_own")[row]), int(info["voxel_levels"]) + (
                    1 if info["mesh_representation"] is not None else 0
                ),
                row,
            )
            self.assertEqual(int(proj.voxels_own[row]), int(sum(
                rep_rows(res)["num_voxels"][int(c)] for c in facade(res, "node_voxel_representations")(node)
            )), row)
            default = info["default_representation"]
            if default is None:
                self.assertEqual(int(column(proj, "rep_index")[row]), int(K_INVALID_INDEX), row)
                self.assertEqual(int(proj.rep_kind[row]), int(REP_NONE), row)
                continue
            self.assertEqual(int(column(proj, "rep_index")[row]), int(default["representation_index"]), row)
            self.assertEqual(
                proj.rep_kind_name(row), "voxel" if default["is_voxel"] else "mesh", row
            )

    def test_representative_matches_default_representation_on_every_tier(self):
        # type: () -> None
        for key in ("D", "C", "B"):
            res = loaded(key)
            proj = res.hierarchy_projection()
            for node in range(res.node_count()):
                row = int(proj.row_of_node[node])
                chosen = res.default_representation(node)
                if chosen is None:
                    self.assertEqual(int(column(proj, "rep_index")[row]), int(K_INVALID_INDEX), key)
                    continue
                self.assertEqual(int(column(proj, "rep_index")[row]), int(row_of(chosen)), "%s %d" % (key, node))
                want = REP_VOXEL if chosen.kind == "voxel" else REP_MESH
                self.assertEqual(int(proj.rep_kind[row]), int(want), "%s %d" % (key, node))

    def test_projection_does_not_call_the_per_node_api(self):
        # type: () -> None
        """Proves the O(nodes) claim structurally, not by timing.

        Every per node accessor of the resource is replaced by a function that
        raises, so a build that walks nodes one at a time fails here even if a
        future machine made the timing test meaningless.
        """
        res = loaded("D")
        res.invalidate_hierarchy_projection()
        names = tuple(
            class_attr(AtreeResource, name)
            for name in (
                "node_summary",
                "representation_summary",
                "representations",
                "default_representation",
                "node_children",
                "node_voxel_representations",
                "node_mesh_representation",
                "is_leaf",
            )
        )
        saved = {}

        def boom(*args, **kwargs):
            # type: (object, object) -> None
            raise AssertionError("per node accessor called during projection build")

        for name in names:
            saved[name] = getattr(AtreeResource, name)
            setattr(AtreeResource, name, boom)
        try:
            proj = res.hierarchy_projection()
        finally:
            for name in names:
                setattr(AtreeResource, name, saved[name])
        self.assertEqual(proj.row_count, res.node_count())
        # restoring the methods must restore the behaviour, not the cache.
        self.assertIsNotNone(res.node_summary(0))

    def test_geometry_cache_and_projection_are_independent(self):
        # type: () -> None
        """A decode miss must not cost a hierarchy rebuild, and vice versa."""
        res = loaded("D")
        first = res.hierarchy_projection()
        self.assertIs(res.hierarchy_projection(), first)
        res.clear_geometry_cache()
        self.assertIs(res.hierarchy_projection(), first)
        res.geometry(int(column(first, "rep_index")[0]))
        res.clear_geometry_cache()
        self.assertIs(res.hierarchy_projection(), first)
        res.invalidate_hierarchy_projection()
        second = res.hierarchy_projection()
        self.assertIsNot(second, first)
        self.assertEqual(second.node_at_row.tolist(), first.node_at_row.tolist())
        self.assertIs(res.hierarchy_projection(), second)

    def test_subtree_rollup_matches_a_recursive_reference(self):
        # type: () -> None
        res = loaded("D")
        proj = res.hierarchy_projection()
        ref = dfs_reference(res.nodes)
        rng = np.random.RandomState(20261201)
        values = rng.randint(0, 97, size=proj.row_count).astype(np.int64)
        expected = [int(values[row: row + int(proj.subtree_size[row])].sum())
                    for row in range(proj.row_count)]
        rolled = proj.subtree_rollup(values)
        np.testing.assert_array_equal(rolled, expected)
        # The hand written slice sum is the same answer twice, computed by a
        # different route: a prefix sum against a per row loop.
        for row in range(proj.row_count):
            stop = row + int(ref["subtree_size"][row])
            self.assertEqual(
                int(rolled[row]),
                sum(int(values[node]) for node in ref["node_at_row"][row:stop]),
                row,
            )
            self.assertEqual(int(ref["subtree_size"][row]), int(proj.subtree_size[row]))
        self.assertEqual(int(rolled[0]), int(values.sum()))

    def test_representation_element_arrays_match_representation_summary(self):
        # type: () -> None
        """The batch counts the per node summary promised but never derived."""
        res = loaded("D")
        proj = res.hierarchy_projection()
        for representation in range(facade(res, "representation_count")()):
            summary = facade(res, "representation_summary")(representation)
            is_voxel = bool(facade(res, "is_voxel_representation")(representation))
            self.assertEqual(bool(column(proj, "representation_is_voxel")[representation]), is_voxel, representation)
            self.assertEqual(int(column(proj, "representation_triangles")[representation]), int(summary["triangles"]), representation)
            self.assertEqual(int(column(proj, "representation_voxels")[representation]), int(summary["voxels"]), representation)
            self.assertEqual(int(column(proj, "representation_bricks")[representation]), int(summary["bricks"]), representation)
            self.assertEqual(int(column(proj, "representation_elements")[representation]), int(summary["elements"]), representation)
            self.assertEqual(
                int(column(proj, "representation_elements")[representation]),
                int(res.geometry(representation).element_material.shape[0]),
                representation,
            )

    def test_own_counts_equal_the_sum_of_the_owned_representations(self):
        # type: () -> None
        res = loaded("D")
        proj = res.hierarchy_projection()
        for node in range(res.node_count()):
            row = int(proj.row_of_node[node])
            representations = list(facade(res, "node_voxel_representations")(node))
            mesh = facade(res, "node_mesh_representation")(node)
            if mesh is not None:
                representations.append(mesh)
            self.assertEqual(int(column(proj, "reps_own")[row]), len(representations), node)
            self.assertEqual(
                int(proj.triangles_own[row]),
                int(sum(column(proj, "representation_triangles")[c] for c in representations)),
                node,
            )
            self.assertEqual(
                int(proj.voxels_own[row]),
                int(sum(column(proj, "representation_voxels")[c] for c in representations)),
                node,
            )
            self.assertEqual(
                int(proj.elements_own[row]),
                int(sum(column(proj, "representation_elements")[c] for c in representations)),
                node,
            )

    def test_subtree_totals_are_the_sum_of_the_subtree(self):
        # type: () -> None
        res = loaded("D")
        proj = res.hierarchy_projection()
        for row in range(proj.row_count):
            stop = row + int(proj.subtree_size[row])
            for name in (
                "reps",
                "triangles",
                "voxels",
                "elements",
            ):
                # A28/A30/A31 give the representation count columns the projection's own
                # short prefix, so the rollup pair is ``reps_own``/``reps_subtree``; the
                # other three keep the noun they were built from.
                own = getattr(proj, "%s_own" % name)
                subtree = getattr(proj, "%s_subtree" % name)
                self.assertEqual(
                    int(subtree[row]), int(own[row:stop].sum()), "%s row %d" % (name, row)
                )
        self.assertEqual(int(proj.triangles_subtree[0]), int(proj.triangles_own.sum()))
        self.assertEqual(int(proj.voxels_subtree[0]), int(proj.voxels_own.sum()))

    def test_counts_zero_is_the_material_blob_bytes_not_a_node_count(self):
        # type: () -> None
        """``counts[0]`` is bytes of NUL terminated names (FORMAT.md section 3).

        Reading it as a node count would size the Outliner from the material table,
        so the index that means nodes is pinned by name as well as by number.
        """
        node_index = C.ARRAY_NAMES.index("nodes")
        self.assertEqual(node_index, 2)
        self.assertEqual(C.ARRAY_NAMES[0], "material_names")
        self.assertEqual(C.ARRAY_ELEMENT_SIZES[0], 1)
        self.assertEqual(C.ARRAY_ELEMENT_SIZES[node_index], C.NODE_DTYPE.itemsize)
        for key in ("A", "B", "C", "D"):
            res = loaded(key)
            counts = res.header.counts
            self.assertEqual(len(counts), 11)
            self.assertEqual(int(counts[node_index]), res.node_count(), key)
            self.assertEqual(int(counts[0]), int(res.material_name_blob.shape[0]), key)
            self.assertGreater(int(counts[0]), res.num_materials, key)
            # a NUL terminated blob, which is what the count describes: bytes and
            # terminators, never a number of things the hierarchy could iterate.
            self.assertGreater(int((res.material_name_blob == 0).sum()), 0, key)
            self.assertEqual(
                len(res.material_names), res.num_materials, key
            )
            proj = res.hierarchy_projection()
            self.assertEqual(proj.row_count, int(counts[node_index]), key)
            self.assertNotEqual(proj.row_count, int(counts[0]), key)
            # the node array is exactly counts[2] * 76 bytes of payload
            self.assertEqual(
                res.nodes.nbytes, int(counts[node_index]) * C.NODE_DTYPE.itemsize, key
            )

    def test_projection_matches_the_hierarchy_index_leaf_mask(self):
        # type: () -> None
        for key in ("D", "A"):
            res = loaded(key)
            proj = res.hierarchy_projection()
            np.testing.assert_array_equal(
                proj.leaf, np.asarray(res.hierarchy.leaf_mask.tolist(), dtype=bool), key
            )
            self.assertEqual(
                int(proj.leaf.sum()), int(np.count_nonzero(res.hierarchy.leaf_mask)), key
            )

    def test_fifty_cache_hits_stay_below_one_build(self):
        # type: () -> None
        """A view rebuild is free: the cost is the first build, not the reads.

        Fifty hits is more than any Outliner rebuild loop needs, and it has to stay
        cheaper than the single build it avoids. The identity of the cached object is
        pinned by ``test_geometry_cache_and_projection_are_independent``.

        The build side is the resource's own first read. It used to be a separately
        constructed projection, which does not fill ``res``'s cache, so the loop that was
        meant to price 50 reads priced one build plus 49 reads instead: measured on this
        box, 0.86 ms of "hits" against 0.93 ms of "build", a verdict that flipped with any
        scheduler preemption and that CONTRACT.md 10.8 cannot honour as a budget for the
        reason this file gives two tests below for the tier table -- a sample this close to
        the timer resolution is not a claim. Read the cache's own way, the same assertion
        sits ~270x inside its bound (0.9 ms of build against 3 us of reads), so it still fails the
        regression it exists to catch and stops failing the machine it ran on.
        """
        res = loaded("A")
        res.invalidate_hierarchy_projection()
        start = time.perf_counter()
        res.hierarchy_projection()
        batch = time.perf_counter() - start
        start = time.perf_counter()
        for _ in range(50):
            res.hierarchy_projection()
        cached = time.perf_counter() - start
        _record("projection cache hit x50", cached)
        _record("projection cold build sample (A)", batch)
        self.assertLess(
            cached,
            batch,
            "50 cache hits (%.6f s) exceeded one build (%.6f s)" % (cached, batch),
        )

    def test_the_ratio_holds_on_every_shipped_tier(self):
        # type: () -> None
        """D, C, B and A each print a batch/per node pair; only ratios are gated.

        The factor has to stay wide as the tree grows, otherwise the batch call is
        just moving the per node cost somewhere else. The eight recorded labels are
        the A/B/C/D table the wave report quotes: absolute milliseconds are reported
        and never asserted, and the scaling of the batch side across four row counts
        (291, 1235, 1573, 2361) is read from those records rather than gated here,
        because a sub millisecond sample is too close to the timer resolution to be a
        budget. The structural half of the same claim is
        ``test_projection_does_not_call_the_per_node_api``, which refuses to let any
        per node accessor run while a projection is built.
        """
        for key in ("D", "C", "B", "A"):
            res = loaded(key)
            batch, per_node = batch_and_sweep(res, key)
            self.assertLess(
                batch * 6.0,
                per_node,
                "tier %s: batch build %.6f s vs %d node_summary calls %.6f s"
                % (key, batch, res.node_count(), per_node),
            )

    def test_read_of_every_row_is_a_gather_away(self):
        # type: () -> None
        """The Outliner's actual read pattern: two slices, no Python per row."""
        res = loaded("A")
        proj = res.hierarchy_projection()
        start = time.perf_counter()
        rows = np.arange(proj.row_count)
        labels = proj.rep_kind[rows]
        counts = proj.triangles_subtree[rows]
        gathered = column(proj, "representation_triangles")[column(proj, "rep_index")[rows] % facade(res, "representation_count")()]
        read = time.perf_counter() - start
        _record("projection row read (A, %d rows)" % proj.row_count, read)
        self.assertEqual(labels.shape, (proj.row_count,))
        self.assertEqual(counts.shape, (proj.row_count,))
        self.assertEqual(gathered.shape, (proj.row_count,))
        # Every node of the shipped assemblies owns geometry, so no row is left
        # without a kind, and both kinds occur.
        self.assertIn(int(labels.min()), (int(REP_VOXEL), int(REP_MESH)))
        self.assertIn(int(labels.max()), (int(REP_VOXEL), int(REP_MESH)))
        self.assertEqual(int((labels == REP_NONE).sum()), 0)
        self.assertGreater(int((labels == REP_MESH).sum()), 0)
        self.assertGreater(int((labels == REP_VOXEL).sum()), 0)
        self.assertGreaterEqual(int(counts.max()), int(counts.min()))
        # No absolute millisecond bound here (contract 10.31): the point of the
        # measurement is reported, and the load witness says what the machine was.


    def test_projection_follows_links_not_stored_order(self):
        # type: () -> None
        """Same tree with every node id renamed, so rows must follow the links.

        The shipped tables are DFS preorder, which makes a row and a node id the
        same number and hides any code that reads the payload order. Reversing the
        ids keeps the tree valid and breaks that coincidence everywhere at once.
        """
        res = loaded("D")
        forward = res.hierarchy_projection()
        count = forward.row_count
        order = np.arange(count - 1, -1, -1)
        remap = order.astype(np.uint32)
        nodes = res.nodes[order].copy()
        for field in ("child0", "child1"):
            old_ids = nodes[field].astype(np.int64)
            absent = old_ids == int(K_INVALID_INDEX)
            safe = np.where(absent, 0, old_ids)
            nodes[field] = np.where(
                absent, np.uint32(K_INVALID_INDEX), remap[safe]
            ).astype(np.uint32)
        proj = HierarchyProjection(nodes, rep_rows(res), voxel_ids(res))
        self.assertEqual(proj.row_count, count)
        self.assertNotEqual(proj.node_at_row.tolist(), forward.node_at_row.tolist())
        # Rows are the same DFS positions, so the structural answers agree and only
        # the node ids carried inside them move.
        self.assertEqual(
            [int(remap[n]) for n in forward.node_at_row], proj.node_at_row.tolist()
        )
        for name in (
            "depth",
            "parent_row",
            "subtree_size",
            "child_indptr",
            "child_rows",
            "root_rows",
            "reps_own",
            "triangles_own",
            "voxels_own",
            "elements_own",
            "reps_subtree",
            "triangles_subtree",
            "voxels_subtree",
            "elements_subtree",
            "rep_kind",
            "rep_index",
        ):
            np.testing.assert_array_equal(
                getattr(proj, column_name(proj, name)),
                getattr(forward, column_name(forward, name)),
                name,
            )


@unittest.skipUnless(assets_ready(), "test assets are not present")
class ContainerHeaderMagicTest(unittest.TestCase):
    """Pins the two reasons ``ContainerHeader.to_dict``'s replace handler is dead.

    ``container.py`` decodes the magic with ``errors="replace"``. It is documented
    there as unreachable: the method has no caller, and ``parse_header`` is the
    only place a header is built and validates first. Both halves are asserted so
    the comment cannot rot into a wish.
    """

    def test_container_header_is_built_only_inside_container_py(self):
        # type: () -> None
        """Reason one of the two: no other module even names the class.

        ``read_container`` and ``AtreeResource.summary`` hand out the header
        object, but nothing constructs one, so ``to_dict`` can only ever see a
        header that came from ``parse_header``.
        """
        named = []
        for path in sorted((ROOT / "atreeviewer").glob("**/*.py")):
            if path.name == "container.py":
                continue
            if "ContainerHeader" in path.read_text(encoding="ascii"):
                named.append(path.name)
        self.assertEqual(named, [])
        container = (ROOT / "atreeviewer" / "core" / "container.py").read_text(
            encoding="ascii"
        )
        tree = ast.parse(container, filename="container.py")
        constructions = []
        for node in ast.walk(tree):
            if isinstance(node, ast.Call) and getattr(node.func, "id", "") == "ContainerHeader":
                constructions.append(node.lineno)
        # Reason two: the single construction site is parse_header, and it validates.
        self.assertEqual(len(constructions), 1, constructions)
        source_lines = container.splitlines()
        self.assertIn("header = ContainerHeader(", source_lines[constructions[0] - 1])
        # assertTrue on a derived boolean, so a failure stays one line instead of
        # dumping the whole module into the suite log.
        self.assertTrue("header.validate()" in container, "parse_header stopped validating")
        self.assertTrue(
            'self.magic.decode("ascii", "replace")' in container,
            "the replace handler disappeared from to_dict",
        )
        self.assertTrue(
            "if self.magic != MAGIC:" in container,
            "the magic guard disappeared from validate",
        )

    def test_a_valid_header_serializes_an_exact_ascii_magic(self):
        # type: () -> None
        for key in ("D", "A"):
            header = loaded(key).header
            self.assertEqual(header.magic, C.MAGIC, key)
            data = header.to_dict()
            self.assertEqual(data["magic"], "ATRE", key)
            self.assertEqual(len(data["magic"]), 4, key)
            self.assertTrue(all(ord(ch) <= 127 for ch in data["magic"]), key)
            self.assertNotIn("?", data["magic"])
            json.dumps(data)

    def test_a_non_ascii_magic_never_reaches_serialization(self):
        # type: () -> None
        """Delete the ``!= MAGIC`` guard in validate() and this test goes red.

        Each candidate is exactly four bytes, holds a byte above 127 and ends in a
        byte that survives the fixed size field (``numpy`` strips a trailing NUL from
        a ``S4``, so a candidate ending in 0x00 would report two bytes rather than
        four). The guard is then the only thing standing between them and
        ``to_dict``: the read refuses, names the raw bytes, and no header object ever
        exists to serialize. ``repr`` of bytes is ASCII by construction, which is what
        keeps the message itself inside the single line ASCII envelope.
        """
        raw = bytearray((ASSETS / FILES["D"]).read_bytes())
        self.assertEqual(bytes(raw[0:4]), C.MAGIC)
        for bad in (b"\xff\xfe\xfd\xfc", b"\x80\x81\x82\x83", b"A\xc3\xa9t"):
            self.assertEqual(len(bad), 4, bad)
            self.assertTrue(any(byte > 127 for byte in bad), bad)
            self.assertNotEqual(bad[-1], 0, bad)
            patched = bytearray(raw)
            patched[0:4] = bad
            self.assertEqual(len(patched), len(raw))
            header = None
            with self.assertRaises(AtreeFormatError) as caught:
                header = C.parse_header(bytes(patched))
            self.assertIsNone(header)
            text = str(caught.exception)
            self.assertIn("not an Assembly Tree file: magic is", text)
            self.assertIn(repr(bad), text)
            self.assertTrue(all(ord(ch) <= 127 for ch in text), text)

    def test_a_normal_bit_count_the_record_cannot_store_is_refused(self):
        # type: () -> None
        """A header claiming a wider octahedral quantum must not reach the decoder.

        ``appendNormal`` writes the pair as two u8 lanes (``attribute_dtype`` builds the
        field as ``(u1, (2,))``), so ``bits`` above 8 describes a grid the bytes cannot
        hold.  The decoder cannot discover this on its own: it divides by
        ``max((1 << bits) - 1), 1)`` and returns normalized vectors that look fine.
        Measured on asset D with ``normal_bits = 16``, every one of the decoded normals
        lands in the far hemisphere, which is the shape this guard exists to prevent.
        """
        raw = bytearray((ASSETS / FILES["D"]).read_bytes())
        self.assertEqual(
                int.from_bytes(
                    bytes(
                        raw[
                            C.DOCUMENTED_OFFSETS["normal_bits"]
                            : C.DOCUMENTED_OFFSETS["normal_bits"] + 4
                        ]
                    ),
                    "little",
                ),
                8,
            )
        for bad in (0, 9, 16, 32):
            patched = bytearray(raw)
            bits_at = C.DOCUMENTED_OFFSETS["normal_bits"]
            patched[bits_at : bits_at + 4] = int(bad).to_bytes(4, "little")
            with self.assertRaises(AtreeFormatError) as caught:
                C.parse_header(bytes(patched))
            text = str(caught.exception)
            self.assertIn("normal_bits %d is not supported" % bad, text)
            self.assertTrue(all(ord(ch) <= 127 for ch in text), text)

    def test_the_octahedral_decoder_refuses_a_bit_count_above_the_storage(self):
        # type: () -> None
        """Second line of defence: the decode primitive itself, not only the header."""
        for bad in (0, 9, 16, 32):
            with self.assertRaises(AtreeFormatError) as caught:
                D.octahedron_decode_xy([1], [2], bad)
            self.assertIn("octahedral bit count out of range", str(caught.exception))
        # 8 is the shipped width and stays accepted.
        self.assertEqual(D.octahedron_decode_xy([0], [128], 8).shape, (1, 3))


class FallbackHeaderSymmetryTest(unittest.TestCase):
    """``--fallback-reader`` may not answer about a container the default reader calls corrupt.

    10.71 tightened ``core.container.ContainerHeader.validate`` and left the CLI's mirror
    header reader holding the older half of that list. The two readers then disagreed about
    the same bytes on the same machine: the mirror took any flag pattern with bit 0 clear as
    "uncompressed", accepted a wider ``uv_bits`` and a fifth uv set, and let
    ``num_materials`` claim more names than the blob holds -- after which it decoded
    whatever stride it liked and printed numbers. Each case patches one documented header
    field of a readable file and asks both parsers, so a rule that lands on one side only
    is red rather than a difference someone discovers at runtime.
    """

    #: ``(field, patched value, the fragment both readers were made to share)``.
    #:
    #: The offset is looked up by field name in ``container.DOCUMENTED_OFFSETS`` rather
    #: than spelled here. That table is pinned byte for byte to docs/FORMAT.md 2 by
    #: ``HeaderLayoutTest.test_documented_field_offsets``, so a header reshuffle moves
    #: each probe with the format instead of quietly poking a neighbouring field -- the
    #: v3 build of this list pointed normal_bits at 124, which in format 5 is the second
    #: count word, and the mutation was caught by the payload size check first.
    CASES = (
        ("flags", 0x04, "unknown container flag bits 0x4 set"),
        ("normal_bits", 16, "normal_bits 16 is not supported"),
        ("uv_bits", 8, "only 16 bit UV quantization is supported, got 8"),
        ("num_tex_coords", 5, "num_tex_coords 5 out of range 0..4"),
    )

    @staticmethod
    def patch(raw, offset, value):
        # type: (bytes, int, int) -> bytes
        """``raw`` with one ``u32`` header field replaced."""
        blob = bytearray(raw)
        blob[offset:offset + 4] = int(value).to_bytes(4, "little")
        return bytes(blob)

    def mirror_message(self, blob, field):
        # type: (bytes, str) -> str
        """The fallback reader's refusal of ``blob``, taken through its public entry.

        ``cli/_fallback.py`` states the stage order in one private place: ``_parse``
        (``_fallback.py:615``) runs ``_parse_header`` then ``_parse_payload``. Above it sits the
        public entry, the constructor, which reads a file and reaches that order
        (``_fallback.py:601-607``, with ``load`` at 609 as the alias), so the patched bytes go
        to a temp file and ``FallbackResource.load`` is what is asked -- a boundary call rather
        than a call into a helper that may be rearranged without the published behaviour
        changing. That entry prefixes the basename on a
        header refusal, which is why the caller compares containment rather than equality.
        The fallback stands on its own error base, because it has to work in a process
        where ``atreeviewer.core`` cannot be imported at all; asserting the core class
        here would turn a real refusal into an unrelated error escaping the assertion.
        """
        from atreeviewer.cli import _fallback

        with tempfile.TemporaryDirectory(prefix="atree_mirror_") as tmp:
            path = os.path.join(tmp, "mirror_%s.atree" % field)
            with open(path, "wb") as handle:
                handle.write(blob)
            with self.assertRaises(
                    _fallback.AtreeFormatError,
                    msg="the fallback accepted a header carrying a bad %s" % field) as caught:
                _fallback.FallbackResource.load(path)
        return str(caught.exception)

    def read_both(self, blob, fragment, field):
        # type: (bytes, str, str) -> None
        with self.assertRaises(AtreeFormatError) as core:
            C.parse_header(blob)
        self.assertIn(fragment, str(core.exception), "core answered %r for %s"
                      % (str(core.exception), field))
        message = self.mirror_message(blob, field)
        self.assertIn(fragment, message,
                      "the fallback reader answered %r for %s, so a session started with "
                      "--fallback-reader reports a header the default reader refuses"
                      % (message, field))
        self.assertTrue(
            all(ord(ch) <= 127 for ch in message),
            "a fallback refusal must stay inside the one line ASCII envelope: %r"
            % (message,),
        )

    def test_the_mirror_refuses_the_headers_the_reader_refuses(self):
        # type: () -> None
        raw = (ASSETS / FILES["D"]).read_bytes()
        untouched = C.parse_header(raw)
        for name, value, fragment in self.CASES:
            current = getattr(untouched, name)
            self.assertNotEqual(int(current), int(value), "%s already was %d" % (name, value))
            self.read_both(
                self.patch(raw, C.DOCUMENTED_OFFSETS[name], value), fragment, name
            )

    def test_a_name_count_the_blob_cannot_hold_is_refused_by_both(self):
        # type: () -> None
        """``num_materials`` past ``counts[0]`` walks the name reader into the next array."""
        raw = (ASSETS / FILES["D"]).read_bytes()
        header = C.parse_header(raw)
        blob = int(header.counts[0])
        self.assertGreater(blob, 1, "asset D has no material names to overflow")
        fragment = "num_materials %d exceeds the %d byte material name blob" % (blob + 1, blob)
        # num_materials is at 116 in the format 5 header, the last word before the eleven
        # count words; 184 is payload bytes in a 168 byte frame.
        self.read_both(
            self.patch(raw, C.DOCUMENTED_OFFSETS["num_materials"], blob + 1),
            fragment,
            "num_materials",
        )


class FallbackVoxelFieldTest(unittest.TestCase):
    """The mirror's ``Geometry`` is the same shape of answer as the core one, field for field.

    ``FallbackGeometry.__init__`` took a fixed keyword list and read only ``voxel_size``
    from it, so the four brick arrays the core reader writes -- ``brick_counts``,
    ``voxel_brick_index``, ``brick_origin``, ``brick_extent`` -- were dropped on the floor
    whatever the decoder had found. ``render/voxel.py`` asks those names for the
    ``voxel_brick`` granularity through ``getattr(geo, name, None) is None``, which reads a
    missing field as "this asset has no bricks", so the request fell back to boxes per
    voxel every frame and said nothing about it. Extra keywords were accepted and ignored
    too, so a caller could hand the mirror a field name it had mistyped.
    """

    @classmethod
    def setUpClass(cls):
        # type: () -> None
        cls.path = str(ASSETS / FILES["D"])
        from atreeviewer.cli import _fallback

        cls.FB = _fallback

    def voxel_representation(self):
        # type: () -> tuple
        fallback = self.FB.FallbackResource.load(self.path)
        core = AtreeResource.load(self.path)
        representation_index = next(
            index for index in range(facade(fallback, "representation_count")())
            if facade(fallback, "is_voxel_representation")(index)
        )
        return fallback.geometry(representation_index), core.geometry(representation_index), representation_index

    def test_a_fallback_voxel_representation_carries_the_brick_tables(self):
        # type: () -> None
        mirror, real, representation_index = self.voxel_representation()
        self.assertGreater(int(real.brick_counts.shape[0]), 0, "asset D representation %d has no bricks" % representation_index)
        for name in ("brick_counts", "voxel_brick_index", "brick_origin", "brick_extent"):
            value = getattr(mirror, name, None)
            self.assertIsNotNone(value, "the fallback dropped %s" % name)
            self.assertEqual(
                np.asarray(value).shape, np.asarray(getattr(real, name)).shape,
                "%s is %s from the fallback and %s from the core reader"
                % (name, np.asarray(value).shape, np.asarray(getattr(real, name)).shape),
            )
            np.testing.assert_array_equal(
                np.asarray(value), np.asarray(getattr(real, name), np.asarray(value).dtype),
                err_msg="%s disagrees between the two readers on representation %d" % (name, representation_index),
            )
            self.assertEqual(
                np.asarray(value).dtype, np.asarray(getattr(real, name)).dtype,
                "%s reached the renderer as %s, which is not the dtype Geometry declares"
                % (name, np.asarray(value).dtype),
            )
        self.assertEqual(int(mirror.brick_counts.sum()), int(mirror.vertex_count()))
        self.assertEqual(mirror.as_dict()["bricks"], int(mirror.brick_counts.shape[0]))

    def test_the_brick_granularity_paints_from_a_fallback_representation(self):
        # type: () -> None
        """``voxel_brick`` used to raise on every frame of a fallback session."""
        from atreeviewer.render.geometry import pack_voxel_records

        mirror, _real, _representation = self.voxel_representation()
        records, side = pack_voxel_records(mirror, "voxel_brick")
        self.assertEqual(records.shape[0], int(mirror.brick_counts.shape[0]))
        self.assertEqual(records.shape[1], 28)
        self.assertGreater(side, 0.0, "a brick box with no edge cannot be painted")

    def test_an_unknown_field_name_is_refused_rather_than_ignored(self):
        # type: () -> None
        """The mirror's field list is a contract, not a suggestion.

        ``brick_count`` is a derived property on ``Geometry``, never a stored field, so
        passing one is a caller that has mistyped a name -- exactly how a field can go
        missing from a decode and stay unnoticed.
        """
        geo = self.FB.FallbackGeometry(voxel_size=0.5)
        self.assertAlmostEqual(float(geo.voxel_size), 0.5)
        with self.assertRaises(self.FB.AtreeFormatError) as caught:
            self.FB.FallbackGeometry(voxel_size=0.5, brick_count=6)
        message = str(caught.exception)
        self.assertIn("brick_count", message, message)
        for name in ("brick_counts", "voxel_size"):
            self.assertIn(name, message, "the refusal must name the fields that do exist")


class EmptyBrickRefusalTest(unittest.TestCase):
    """A brick that holds nothing is refused where the file states it, by both readers.

    FORMAT.md 4 orders a representation's bricks by strictly increasing ``vertex_offset`` and
    places a brick's voxels at ``[vertex_offset, vertex_offset + popcount(mask))``, so a
    mask with no bit set has nowhere to start: it would begin on its predecessor's index.
    Nothing enforced that. ``resource`` only checked that the popcounts summed to
    ``num_voxels``, and the fallback reader checked even less, so an empty brick reached
    ``render/voxel.py`` as a box to paint and a zero-length gather to average, and the
    first complaint the controller heard was a bare numpy broadcast error with no representation
    number in it. The mutation below empties the last brick of a real representation and lowers
    ``num_voxels`` by exactly its popcount, which leaves the sum rule satisfied so the
    shape rule is the one that has to answer.
    """

    @classmethod
    def setUpClass(cls):
        # type: () -> None
        if SYNTH is None:
            raise unittest.SkipTest("synthetic asset writer is not present")
        from atreeviewer.cli import _fallback

        synth_assets, _synth_atree = SYNTH
        cls.FB = _fallback
        cls._tmp = tempfile.TemporaryDirectory(prefix="atree_brick_")
        cls.addClassCleanup(cls._tmp.cleanup)
        # Uncompressed, because the mutation is made to the stored bytes.
        base = synth_assets.write_default_asset(
            str(Path(cls._tmp.name) / "base.atree"), compress=False
        )
        cls.raw = Path(str(base["path"])).read_bytes()
        cls.header = C.parse_header(bytes(cls.raw))
        clean = AtreeResource.load(str(base["path"]))
        cls.representation_index = next(
            index for index in range(facade(clean, "representation_count")())
            if facade(clean, "is_voxel_representation")(index)
            and int(rep_rows(clean)[index]["num_bricks"]) > 1
        )
        record = rep_rows(clean)[cls.representation_index]
        cls.brick_count = int(record["num_bricks"])
        cls.brick_offset = int(record["brick_offset"])
        cls.num_voxels = int(record["num_voxels"])

    def array_start(self, index):
        # type: (int) -> int
        """Where array ``index`` begins in the file, for an uncompressed payload."""
        counts = [int(c) for c in self.header.counts]
        return C.HEADER_SIZE + sum(
            counts[i] * C.ARRAY_ELEMENT_SIZES[i] for i in range(index)
        )

    def bricks_start(self):
        # type: () -> int
        # Spelled through the array table rather than a slot number: format 4 carried twelve
        # arrays and put ``bricks`` at 10, format 5 has eleven and puts it at 9.
        return self.array_start(C.ARRAY_NAMES.index("bricks"))

    def test_an_empty_brick_is_named_by_both_readers(self):
        # type: () -> None
        raw = bytearray(self.raw)
        last = self.brick_offset + self.brick_count - 1
        at = self.bricks_start() + C.BRICK_DTYPE.itemsize * last
        mask = (
            int.from_bytes(bytes(raw[at:at + 4]), "little")
            | int.from_bytes(bytes(raw[at + 4:at + 8]), "little") << 32
        )
        held = bin(mask).count("1")
        self.assertGreater(held, 0, "the last brick of representation %d was already empty" % self.representation_index)
        self.assertLess(held, self.num_voxels, "emptying it removed the whole representation")
        raw[at:at + 8] = b"\0" * 8
        representation_at = self.array_start(C.ARRAY_NAMES.index("representations"))
        # ``num_voxels`` is addressed by name for the same reason the brick array is: format 4 kept
        # it at field offset 44 of a wider record, and the 44 of a 56 byte format 5 row is
        # ``num_bricks``, which would have left the mask sum rule broken and the test green on the
        # wrong refusal.
        num_voxels_at = REPRESENTATION_DTYPE.fields["num_voxels"][1]
        # Addressed by row as well as by name: the head of the array is representation 0, which a
        # format 5 bake fills with a mesh row, so an offset from the array start alone would lower
        # the count of a row this case never emptied and leave the mutated row's claim standing.
        row_at = representation_at + self.representation_index * REPRESENTATION_DTYPE.itemsize
        raw[row_at + num_voxels_at : row_at + num_voxels_at + 4] = int(
            self.num_voxels - held
        ).to_bytes(4, "little")
        self.assertEqual(len(raw), len(self.raw))
        path = str(Path(self._tmp.name) / "empty_brick.atree")
        Path(path).write_bytes(bytes(raw))
        fragment = "representation %d brick %d holds no voxel" % (self.representation_index, last)

        core = AtreeResource.load(path)
        with self.assertRaises(AtreeFormatError) as caught:
            core.geometry(self.representation_index)
        self.assertIn(fragment, str(caught.exception), str(caught.exception))

        mirror = self.FB.FallbackResource.load(path)
        with self.assertRaises(self.FB.AtreeFormatError) as caught:
            mirror.geometry(self.representation_index)
        self.assertIn(
            fragment, str(caught.exception),
            "the fallback reader decoded a brick the core reader refuses: %s"
            % str(caught.exception),
        )


class DepsTest(unittest.TestCase):
    def test_assets_dir_is_discovered_not_hardcoded(self):
        # type: () -> None
        path = _deps.assets_dir()
        self.assertTrue(str(path).endswith(os.path.join("assets", "yoshino_cherry_01")))
        self.assertTrue(path.is_dir())
        for name in FILES.values():
            self.assertTrue((path / name).is_file(), name)

    def test_assets_dir_honours_the_environment(self):
        # type: () -> None
        keep = os.environ.get("ATREEVIEWER_ASSETS")
        os.environ["ATREEVIEWER_ASSETS"] = "Z:/somewhere/else"
        try:
            # assets_dir returns a Path, so compare resolved forms.
            self.assertEqual(Path(_deps.assets_dir()), Path("Z:/somewhere/else"))
        finally:
            if keep is None:
                os.environ.pop("ATREEVIEWER_ASSETS", None)
            else:
                os.environ["ATREEVIEWER_ASSETS"] = keep

    def test_lz4_is_importable(self):
        # type: () -> None
        frame = _deps.ensure_lz4()
        self.assertTrue(hasattr(frame, "decompress"))
        self.assertTrue(_deps.lz4_available())

    def test_find_assets(self):
        # type: () -> None
        names = [p.name for p in find_assets()]
        self.assertEqual(len(names), 4)
        self.assertTrue(all(n.endswith(".atree") for n in names))


@unittest.skipUnless(assets_ready(), "test assets are not present")
class MaterialsTest(unittest.TestCase):
    def test_defaults_and_validation(self):
        # type: () -> None
        params = MaterialParams()
        self.assertEqual(params.alpha_clip, DEFAULT_ALPHA_CLIP)
        self.assertIsNone(params.base_color_map_path)
        self.assertIsNone(params.normal_map_path)
        self.assertEqual(params.map_path("base_color"), None)
        with self.assertRaises(AtreeFormatError):
            params.alpha_clip = 1.5
        with self.assertRaises(AtreeFormatError):
            params.alpha_clip = -0.1
        with self.assertRaises(AtreeFormatError):
            params.alpha_clip = "wide"
        with self.assertRaises(AtreeFormatError):
            MaterialParams(base_color_map_path="bad\x01name.tga")
        with self.assertRaises(AtreeFormatError):
            params.set_map_path("roughness", "x.tga")
        with self.assertRaises(AtreeFormatError):
            MaterialParams.from_dict(["not", "a", "dict"])
        # A nested ``params`` is nothing but the parameter list, so a value that is
        # not an object there is a malformed file, not a v1 preset to be read flat.
        with self.assertRaises(AtreeFormatError):
            MaterialParams.from_dict({"model": "standard", "params": ["roughness", 0.4]})

    def test_a_loaded_material_leaves_no_slider_the_row_has_no_equation_for(self):
        # type: () -> None
        """Cross model parameters may not be written in, only reported as dropped.

        A ``.T3D`` instance carries the overrides it inherited from a parent of
        another family, so its parameter list routinely names a slider the switched
        model never reads.  ``apply_material`` used to write those names anyway with
        ``set_param(keep_model=True)`` -- the one flag that bypasses the
        constructor's refusal -- and nothing showed the value: ``to_dict`` published
        it, ``from_dict`` runs the strict constructor and raised, and ``copy()`` goes
        through the same constructor, so a row the user never edited became
        unsavable and uncopyable.
        """
        class Instance(object):
            def __init__(self, model, params):
                self.model = model
                self.params = params
                self.two_sided = None
                self.alpha_clip = None

        params = MaterialParams()
        reply = params.apply_material(
            Instance(M.MODEL_LEAVES, {
                "normal_strength": 1.5,        # every model has this one
                "translucency_controls": [1.0, 2.0, 1.02],
                "roughness_ao": 0.25,          # trunk only
                "metallic": 0.9,               # standard only
            })
        )
        self.assertEqual(sorted(params.params), sorted(M.default_params(M.MODEL_LEAVES)))
        self.assertAlmostEqual(params.param("normal_strength"), 1.5)
        self.assertNotIn("roughness_ao", params.params)
        self.assertNotIn("metallic", params.params)
        self.assertEqual(sorted(reply["not_applied"]), ["metallic", "roughness_ao"])
        # The answer is a key of the reply even when the file said nothing extra, so
        # an empty list reads as "checked and clean" rather than as an omission.
        self.assertEqual(
            MaterialParams().apply_material(
                Instance(M.MODEL_STANDARD, {"roughness": 0.4})
            )["not_applied"],
            [],
        )
        # The three doors the row leaves by all agree with each other now.
        clone = params.copy()
        self.assertEqual(clone.to_dict(), params.to_dict())
        again = MaterialParams.from_dict(json.loads(json.dumps(params.to_dict())))
        self.assertEqual(again, params)
        self.assertEqual(again.model, M.MODEL_LEAVES)
        self.assertAlmostEqual(again.param("normal_strength"), 1.5)

    def test_double_sided_is_unspecified_until_something_answers_it(self):
        # type: () -> None
        unset = MaterialParams()
        self.assertIsNone(unset.double_sided)
        self.assertIs(unset.resolve_double_sided("/Tree/Materials/Tileable_TwoSided"), True)
        self.assertIs(unset.double_sided, True)
        # Resolving is idempotent and never re-reads the name, so a later call with
        # a different name cannot undo the first answer.
        self.assertIs(unset.resolve_double_sided("/Tree/Materials/Bark"), True)
        self.assertIs(unset.copy().double_sided, True)
        self.assertIs(unset.to_dict()["double_sided"], True)
        single = MaterialParams(double_sided=False)
        self.assertIs(single.resolve_double_sided("/Tree/Materials/TwoSided_Leaf"), False)
        self.assertIs(MaterialParams(double_sided=True).resolve_double_sided("/Tree/Bark"), True)
        self.assertIsNone(MaterialParams.from_dict({"alpha_clip": 0.5}).double_sided)
        self.assertIs(
            MaterialParams(double_sided=np.bool_(True)).double_sided,
            True,
            "numpy bool must be accepted",
        )
        for value in ("yes", [True], {"v": 1}):
            with self.assertRaises(AtreeFormatError):
                MaterialParams(double_sided=value)
            with self.assertRaises(AtreeFormatError):
                MaterialParams().double_sided = value
        for name, expected in (
            ("MAT_TWOSIDED_LEAF", True),
            ("Materials/twoSided_leaf", True),
            ("Materials/Two_Sided_Leaf", False),
            ("Bark", False),
            (None, False),
        ):
            self.assertIs(M.double_sided_from_name(name), expected)

    def test_table_is_the_only_place_the_name_rule_runs(self):
        # type: () -> None
        names = ["/Tree/Materials/Bark", "/Tree/Materials/TwoSided_Leaf", "/Tree/Tileable_TwoSided"]
        table = MaterialTable(
            names, [MaterialParams(), MaterialParams(double_sided=False), MaterialParams()]
        )
        # The unset rows take the answer of their own name, the explicit False wins
        # over the name, and readers always see a plain bool.
        self.assertEqual([table.double_sided(i) for i in range(3)], [False, False, True])
        self.assertTrue(all(row.double_sided is not None for row in table.materials))
        self.assertEqual([p.double_sided for p in table], [False, False, True])
        self.assertIs(table[0], table.params(0))
        self.assertIs(table.materials[0], table.params(0))
        self.assertIs(table.params(0), table[0])
        late = MaterialParams()
        table.set_params(2, late)
        self.assertIs(late.double_sided, True, "a set installed later must also be resolved")
        table.set_params(1, MaterialParams())
        self.assertEqual([table.double_sided(i) for i in range(3)], [False, True, True])
        with self.assertRaises(AtreeFormatError):
            table.set_params(0, "TwoSided")
        with self.assertRaises(AtreeFormatError):
            MaterialTable(names, [MaterialParams(), MaterialParams()])
        with self.assertRaises(AtreeFormatError):
            MaterialTable(names, ["TwoSided", "a", "b"])
        # A name only table resolves too, and the resolved bool is what a preset
        # stores, so the decision survives the file.
        again = MaterialTable.from_dict(json.loads(json.dumps(table.to_dict())))
        self.assertEqual([again.double_sided(i) for i in range(3)], [False, True, True])
        bare = MaterialTable.from_resource(loaded("D"))
        self.assertEqual(
            [bare.double_sided(i) for i in range(len(bare))],
            [name.lower().count("twosided") > 0 for name in bare.names],
        )
        self.assertEqual(bare.double_sided(0), True)

    def test_double_sided_survives_a_preset_round_trip(self):
        # type: () -> None
        table = MaterialTable(["/M/Bark", "/M/TwoSided_Leaf"])
        table.set_params(0, MaterialParams(double_sided=True))
        with tempfile.TemporaryDirectory(prefix="atree_ds_") as tmp:
            path = table.save_preset(Path(tmp) / "ds.json")
            text = path.read_text(encoding="ascii")
            self.assertIn('"double_sided": true', text)
            reloaded = MaterialTable.load_preset(path)
            self.assertEqual([reloaded.double_sided(i) for i in range(2)], [True, True])
            self.assertEqual(reloaded, table)

    def test_set_double_sided_is_the_edit_entry_point(self):
        # type: () -> None
        names = ["/Tree/Materials/TwoSided_Material", "/Tree/Materials/Tileable_Material"]
        table = MaterialTable(names)
        self.assertEqual([table.double_sided(i) for i in range(2)], [True, False])
        # The CLI verb and the UI checkbox must be able to turn a name derived True
        # off, and the name rule must never bring it back.
        self.assertIs(table.set_double_sided(0, False), False)
        self.assertIs(table.double_sided(0), False)
        self.assertIs(table.materials[0].double_sided, False)
        self.assertIs(list(table)[0].double_sided, False)
        self.assertIs(table.params(0).double_sided, False)
        self.assertIs(table[0], table.params(0))
        self.assertIs(table.set_double_sided(1, True), True)
        self.assertIs(table.double_sided(1), True)
        self.assertIs(table.materials[1].double_sided, True)
        # The stored value is explicit, so neither a rebuild over the same names nor a
        # preset round trip can lose the edit, and a neighbouring set_params leaves it.
        rebuilt = MaterialTable.from_dict(json.loads(json.dumps(table.to_dict())))
        self.assertEqual([rebuilt.double_sided(i) for i in range(2)], [False, True])
        self.assertEqual(rebuilt, table)
        table.set_params(0, MaterialParams())
        self.assertEqual([table.double_sided(i) for i in range(2)], [True, True])
        self.assertIs(table.set_double_sided(0, False), False)
        with tempfile.TemporaryDirectory(prefix="atree_ds_set_") as tmp:
            again = MaterialTable.load_preset(table.save_preset(Path(tmp) / "ds.json"))
            self.assertEqual([again.double_sided(i) for i in range(2)], [False, True])
        # Clearing the answer hands the row back to the name rule.
        self.assertIs(table.set_double_sided(0, None), True)
        self.assertIs(table.double_sided(0), True)
        # A numpy bool is the same answer, because a caller may read one out of a
        # structured array before handing it over.
        self.assertIs(table.set_double_sided(1, np.bool_(False)), False)
        self.assertEqual([table.double_sided(i) for i in range(2)], [True, False])
        for index in (2, -1, 99):
            with self.assertRaises(AtreeFormatError) as caught:
                table.set_double_sided(index, True)
            message = str(caught.exception)
            self.assertTrue(message.isascii(), message)
            self.assertNotIn("\n", message)
            self.assertEqual(message, "material index %d out of range 0..1" % index)
        for value in ("on", [True], {"v": 1}):
            with self.assertRaises(AtreeFormatError):
                table.set_double_sided(0, value)
        # Nothing was damaged by the refused calls, and the table stays iterable in the
        # exact size dev2 uploads, which is the surviving guarantee of contract 10.4.
        self.assertEqual([table.double_sided(i) for i in range(2)], [True, False])
        self.assertEqual(len(table), len(list(table)))
        self.assertEqual(len(table), len(table.materials))
        self.assertEqual(len(table), len(names))

    def test_from_dicts_accepts_every_key_alias(self):
        # type: () -> None
        rows = [
            {
                "name": "A/Materials/TwoSided_Bark",
                "base_color_map": "bc.TGA",
                "normal_map": "n.TGA",
                "alpha_clip": 0.4,
            },
            {
                "name": "A/Materials/Skin",
                "diffuse_texture": "d.TGA",
                "normal_texture": "t.TGA",
                "is_two_sided": True,
            },
            {"name": "A/Materials/Leaf", "base_color_map_path": "p.TGA", "two_sided": False},
        ]
        table = MaterialTable.from_dicts(rows)
        self.assertEqual(table.names, [row["name"] for row in rows])
        self.assertEqual(
            [table.base_color_map_path(i) for i in range(3)], ["bc.TGA", "d.TGA", "p.TGA"]
        )
        self.assertEqual([table.normal_map_path(i) for i in range(3)], ["n.TGA", "t.TGA", None])
        self.assertEqual(
            [table.alpha_clip(i) for i in range(3)], [0.4, DEFAULT_ALPHA_CLIP, DEFAULT_ALPHA_CLIP]
        )
        self.assertEqual([table.double_sided(i) for i in range(3)], [True, True, False])
        # A null alias is skipped, so a row that carries both spellings of a slot
        # still reads the one that holds a path.
        mixed = MaterialTable.from_dicts(
            [{"name": "M", "base_color_map_path": None, "base_color_map": "x.TGA"}]
        )
        self.assertEqual(mixed.base_color_map_path(0), "x.TGA")
        with self.assertRaises(AtreeFormatError):
            MaterialTable.from_dicts(["not a row"])

    def test_table_roundtrip_and_windows_paths(self):
        # type: () -> None
        res = loaded("D")
        table = MaterialTable.from_resource(res)
        self.assertEqual(len(table), 2)
        self.assertEqual(table.names, res.material_names)
        self.assertEqual(table.short_names(), ["TwoSided_Material", "Tileable_Material"])
        windows = "C:\\assets\\Material\\Wood_Tile_01.TGA"
        table.set_map(0, "base_color", windows)
        table.set_map(0, "normal", windows)
        table.set_alpha_clip(0, 0.25)
        clone = MaterialTable.from_dict(json.loads(json.dumps(table.to_dict())))
        self.assertEqual(clone, table)
        self.assertEqual(clone.base_color_map_path(0), windows)
        self.assertEqual(clone.normal_map_path(0), windows)
        self.assertEqual(clone.alpha_clip(0), 0.25)
        self.assertEqual(clone.alpha_clip(1), DEFAULT_ALPHA_CLIP)
        self.assertIsNone(clone.base_color_map_path(1))
        with self.assertRaises(AtreeFormatError):
            table.params(9)
        with self.assertRaises(AtreeFormatError):
            table.set_map(-1, "base_color", "x.tga")

    def test_preset_file_is_ascii_and_roundtrips(self):
        # type: () -> None
        res = loaded("D")
        table = MaterialTable.from_resource(res)
        table.set_map(1, "normal", "Material\\Stone_Normal.TGA")
        table.set_map(1, "base_color", "C:\\Temp\\Stone Base Color.TGA")
        table.set_alpha_clip(1, 0.75)
        with tempfile.TemporaryDirectory(prefix="atree_preset_") as tmp:
            path = Path(tmp) / "m.json"
            written = table.save_preset(path)
            self.assertEqual(Path(written), path)
            raw = path.read_bytes()
            for byte in raw:
                self.assertLessEqual(byte, 127, "preset byte %d is not ASCII" % byte)
            self.assertIn(b"Stone_Normal.TGA", raw)
            self.assertIn(b"TwoSided_Material", raw)
            reloaded = MaterialTable.load_preset(path)
            self.assertEqual(reloaded, table)
            self.assertEqual(reloaded.names, table.names)
            self.assertEqual(reloaded.base_color_map_path(1), "C:\\Temp\\Stone Base Color.TGA")
            self.assertEqual(reloaded.alpha_clip(1), 0.75)

    def test_bad_preset_rejected(self):
        # type: () -> None
        with tempfile.TemporaryDirectory(prefix="atree_preset_") as tmp:
            path = Path(tmp) / "bad.json"
            path.write_text("not json at all", encoding="ascii")
            with self.assertRaises(AtreeFormatError):
                MaterialTable.load_preset(path)
            path.write_text(
                json.dumps({"atreeviewer_material_preset": 99, "materials": []}),
                encoding="ascii",
            )
            with self.assertRaises(AtreeFormatError):
                MaterialTable.load_preset(path)
            with self.assertRaises(AtreeIoError):
                MaterialTable.load_preset(Path(tmp) / "missing.json")

    def test_normal_map_convention(self):
        # type: () -> None
        np.testing.assert_allclose(M.normal_from_rg([0.0, 0.0]), [0.0, 0.0, 1.0], atol=1e-6)
        out = M.normal_from_rg([[0.6, 0.0], [0.0, -0.8]])
        self.assertEqual(out.shape, (2, 3))
        self.assertEqual(out.dtype, np.dtype("float32"))
        np.testing.assert_allclose(out[0, :2], [0.6, 0.0])
        np.testing.assert_allclose(out[0, 2], 0.8, atol=1e-6)
        np.testing.assert_allclose(out[1, 2], 0.6, atol=1e-6)
        np.testing.assert_allclose(np.linalg.norm(out, axis=1), [1.0, 1.0], atol=1e-6)
        # Z is rebuilt from XY, so a longer XY pair clamps Z to zero.
        clamped = M.normal_from_rg([[1.4, 0.0]])
        self.assertLessEqual(abs(float(clamped[0, 2])), 1e-6)
        np.testing.assert_allclose(M.normal_z_from_xy([0.0, 0.6], [0.0, 0.0]), [1.0, 0.8], atol=1e-6)
        with self.assertRaises(AtreeFormatError):
            M.normal_from_rg(np.zeros((3, 2), dtype=np.float32).T)

    def test_rgba_helper(self):
        # type: () -> None
        np.testing.assert_allclose(
            M.rgba_to_float32([255, 0, 128, 255]), [1.0, 0.0, 128 / 255.0, 1.0], rtol=1e-6
        )

    def test_params_copy_and_repr(self):
        # type: () -> None
        params = MaterialParams("a.tga", "b.tga", 0.5)
        clone = params.copy()
        self.assertEqual(clone, params)
        clone.alpha_clip = 0.9
        self.assertEqual(params.alpha_clip, 0.5)
        self.assertIn("a.tga", repr(params))


@unittest.skipUnless(assets_ready(), "test assets are not present")
class CameraTest(unittest.TestCase):
    def test_fit_uses_resource_bounds(self):
        # type: () -> None
        res = loaded("D")
        cam = OrbitCamera()
        returned = cam.fit(res.bounds)
        self.assertIs(returned, cam)
        expected = (res.bounds_min.astype(np.float64) + res.bounds_max.astype(np.float64)) / 2.0
        np.testing.assert_allclose(cam.target, expected, rtol=1e-5)
        diagonal = float(np.linalg.norm(res.bounds_max - res.bounds_min))
        self.assertAlmostEqual(cam.distance, diagonal * 1.7, places=3)
        cam.fit((res.bounds_min, res.bounds_max))
        np.testing.assert_allclose(cam.target, expected, rtol=1e-5)
        cam.fit(np.concatenate([res.bounds_min, res.bounds_max]))
        np.testing.assert_allclose(cam.target, expected, rtol=1e-5)
        geo = res.geometry(0)
        cam.fit(geo.bounds)
        self.assertTrue(bool(np.all(np.isfinite(cam.target))))
        with self.assertRaises(AtreeFormatError):
            cam.fit(np.zeros((3, 3), dtype=np.float32))

    def test_up_axis_is_y(self):
        # type: () -> None
        cam = OrbitCamera()
        np.testing.assert_allclose(cam.up, [0.0, 1.0, 0.0])
        cam.set_up([0.0, 0.0, 2.0])
        np.testing.assert_allclose(cam.up, [0.0, 0.0, 1.0])
        with self.assertRaises(AtreeFormatError):
            cam.set_up([float("nan"), 0.0, 0.0])

    def test_wheel_zoom_direction(self):
        # type: () -> None
        cam = OrbitCamera()
        cam.distance = 10.0
        cam.zoom(1)
        self.assertLess(cam.distance, 10.0)
        self.assertAlmostEqual(cam.distance, 9.0, places=9)
        cam.zoom(-1)
        self.assertGreater(cam.distance, 9.0)
        self.assertAlmostEqual(cam.distance, 9.9, places=6)
        cam.distance = 1.0
        for _ in range(4000):
            cam.zoom(1)
        self.assertGreaterEqual(cam.distance, 1e-5)
        cam.distance = 1.0
        for _ in range(4000):
            cam.zoom(-1)
        self.assertLessEqual(cam.distance, 1e7)

    def test_rotate_and_pan_change_state(self):
        # type: () -> None
        res = loaded("D")
        cam = OrbitCamera()
        cam.fit(res.bounds)
        yaw0, pitch0, distance0, target0 = cam.yaw, cam.pitch, cam.distance, cam.target.copy()
        cam.rotate(120.0, -40.0)
        self.assertAlmostEqual(cam.yaw, yaw0 + 1.2, places=9)
        self.assertAlmostEqual(cam.pitch, pitch0 - 0.4, places=9)
        cam.pan(200.0, 50.0)
        self.assertFalse(bool(np.allclose(cam.target, target0)))
        self.assertEqual(cam.distance, distance0)
        self.assertNotEqual(float(np.linalg.norm(cam.target - target0)), 0.0)
        for _ in range(400):
            cam.rotate(0.0, 100.0)
        self.assertLessEqual(cam.pitch, 1.45)
        for _ in range(400):
            cam.rotate(0.0, -100.0)
        self.assertGreaterEqual(cam.pitch, -1.45)
        moved = cam.target.copy()
        cam.pan(0.0, 0.0)
        np.testing.assert_allclose(cam.target, moved)

    def test_view_matrix_maps_target_to_minus_z(self):
        # type: () -> None
        res = loaded("D")
        cam = OrbitCamera()
        cam.fit(res.bounds)
        view = cam.view_matrix()
        self.assertEqual(view.dtype, np.dtype("float32"))
        self.assertEqual(view.shape, (4, 4))
        np.testing.assert_allclose(view[3], [0.0, 0.0, 0.0, 1.0], atol=1e-6)
        double = view.astype(np.float64)
        mapped = double @ np.append(cam.target, 1.0)
        np.testing.assert_allclose(mapped[:2], [0.0, 0.0], atol=1e-3)
        self.assertAlmostEqual(float(mapped[2]), -cam.distance, places=2)
        eye = double @ np.append(cam.eye, 1.0)
        np.testing.assert_allclose(eye[:3], [0.0, 0.0, 0.0], atol=1e-2)
        linear = double[:3, :3]
        np.testing.assert_allclose(linear @ linear.T, np.eye(3), atol=1e-5)
        self.assertAlmostEqual(abs(float(np.linalg.det(linear))), 1.0, places=4)

    def test_camera_basis_helpers(self):
        # type: () -> None
        cam = OrbitCamera()
        cam.fit(loaded("D").bounds)
        self.assertEqual(cam.forward().shape, (3,))
        self.assertAlmostEqual(float(np.linalg.norm(cam.forward())), 1.0, places=9)
        self.assertAlmostEqual(float(np.linalg.norm(cam.right())), 1.0, places=9)
        self.assertAlmostEqual(float(np.linalg.norm(cam.eye_dir())), 1.0, places=9)
        np.testing.assert_allclose(cam.forward(), -cam.eye_dir(), atol=1e-12)
        self.assertEqual(cam.eye.shape, (3,))
        self.assertAlmostEqual(float(np.linalg.norm(cam.eye - cam.target)), cam.distance, places=6)

    def test_state_serialisation(self):
        # type: () -> None
        cam = OrbitCamera()
        cam.fit(loaded("D").bounds)
        cam.rotate(10, 20)
        state = cam.to_dict()
        text = json.dumps(state)
        self.assertTrue(all(ord(ch) < 128 for ch in text))
        other = OrbitCamera()
        other.apply_dict(json.loads(text))
        self.assertAlmostEqual(other.distance, cam.distance, places=9)
        self.assertAlmostEqual(other.yaw, cam.yaw, places=9)
        self.assertAlmostEqual(other.pitch, cam.pitch, places=9)
        np.testing.assert_allclose(other.target, cam.target)
        np.testing.assert_allclose(other.view_matrix(), cam.view_matrix(), atol=1e-6)

    def test_node_transform_matches_instance_rows(self):
        # type: () -> None
        res = loaded("D")
        leaf = next(n for n in range(res.node_count()) if res.is_leaf(n))
        instance = res.node_instance(leaf)
        matrix = res.node_transform(leaf)
        np.testing.assert_allclose(matrix[:3, :], res.instances["transform"][instance])
        np.testing.assert_allclose(matrix[3], [0.0, 0.0, 0.0, 1.0])
        self.assertEqual(matrix.dtype, np.dtype("float32"))
        self.assertEqual(matrix.shape, (4, 4))


class HygieneTest(unittest.TestCase):
    """Rules that hold without loading any asset."""

    #: The documents written by this branch. The repo wide ASCII rule belongs to
    #: ``tools/check_ascii.py``, which the integration gate runs over every text file,
    #: so this suite only has to guard its own sources: another owner's document must
    #: not turn the core tests red here, and a widened set only costs wall clock.
    OWNED_DOCS = ("ARCHITECTURE.md", "FORMAT.md")

    def owned_files(self):
        # type: () -> list
        root = ROOT / "atreeviewer"
        files = [p for p in sorted(root.glob("**/*.py")) if p.parent.name == "core"]
        for extra in (root / "_deps.py", root / "__init__.py"):
            if extra.is_file():
                files.append(extra)
        return files

    def test_core_files_exist(self):
        # type: () -> None
        names = {p.name for p in self.owned_files()}
        for expected in (
            "__init__.py",
            "container.py",
            "resource.py",
            "decode.py",
            "model.py",
            "materials.py",
            "camera.py",
            "errors.py",
        ):
            self.assertIn(expected, names)
        self.assertGreaterEqual(len(self.owned_files()), 8)

    def test_all_owned_sources_are_ascii(self):
        # type: () -> None
        targets = self.owned_files() + [Path(__file__)]
        targets += [
            ROOT / "docs" / name
            for name in self.OWNED_DOCS
            if (ROOT / "docs" / name).is_file()
        ]
        for path in targets:
            raw = path.read_bytes()
            # max() is the C level scan, so a clean file costs one pass. Only a file
            # that actually fails pays for locating the offending byte.
            if max(raw, default=0) > 127:
                offset = next(i for i, b in enumerate(raw) if b > 127)
                self.fail(
                    "%s holds %d non ASCII bytes, first at offset %d line %d"
                    % (
                        path.name,
                        sum(1 for b in raw if b > 127),
                        offset,
                        raw.count(b"\n", 0, offset) + 1,
                    )
                )
            raw.decode("ascii")

    def test_every_module_uses_future_annotations(self):
        # type: () -> None
        for path in self.owned_files():
            text = path.read_text(encoding="ascii")
            self.assertIn(
                "from __future__ import annotations", text, path.name
            )

    def test_core_never_imports_qt_or_wgpu(self):
        # type: () -> None
        banned = {"PySide6", "PyQt5", "PyQt6", "qtpy", "wgpu", "rendercanvas", "lz4"}
        for path in self.owned_files():
            tree = ast.parse(path.read_text(encoding="ascii"), filename=str(path))
            for node in ast.walk(tree):
                if isinstance(node, ast.Import):
                    roots = [alias.name.split(".")[0] for alias in node.names]
                elif isinstance(node, ast.ImportFrom):
                    roots = [(node.module or "").split(".")[0]]
                else:
                    continue
                for module_root in roots:
                    self.assertNotIn(
                        module_root,
                        banned,
                        "%s imports %s at the module level" % (path.name, module_root),
                    )
        # lz4 must only be reachable through the _deps bootstrap.
        from atreeviewer._deps import ensure_lz4

        self.assertTrue(hasattr(ensure_lz4(), "decompress"))

    def test_lz4_is_only_reachable_through_the_bootstrap(self):
        # type: () -> None
        for path in self.owned_files():
            text = path.read_text(encoding="ascii")
            self.assertNotIn("import lz4", text, "%s imports lz4 directly" % path.name)
        container = (ROOT / "atreeviewer" / "core" / "container.py").read_text(encoding="ascii")
        self.assertIn("from .._deps import ensure_lz4", container)
        self.assertIn("frame.decompress(tail)", container)

    def test_no_python_311_only_syntax(self):
        # type: () -> None
        # Parsing with feature_version=(3, 10) rejects the grammar additions of
        # 3.11 and 3.12 (except*, PEP 695 type parameters) while still accepting
        # everything the 3.10 baseline allows.
        for path in self.owned_files() + [Path(__file__)]:
            text = path.read_text(encoding="ascii")
            try:
                tree = ast.parse(text, filename=str(path), feature_version=(3, 10))
            except SyntaxError as exc:
                self.fail("%s is not 3.10 parsable: %s" % (path.name, exc))
            for node in ast.walk(tree):
                try_star = getattr(ast, "TryStar", None)
                if try_star is not None:
                    self.assertNotIsInstance(node, try_star, "%s uses except star" % path.name)
        for path in self.owned_files():
            text = path.read_text(encoding="ascii")
            for token in ("tomllib", "StrEnum", "TaskGroup", "typing.Self", "ExceptionGroup"):
                self.assertNotIn(token, text, "%s references %s" % (path.name, token))

    def test_package_imports_with_qt_absent(self):
        # type: () -> None
        code = (
            "import sys\n"
            "for name in ('PySide6', 'wgpu', 'rendercanvas', 'PySide6.QtCore'):\n"
            "    sys.modules[name] = None\n"
            "import atreeviewer\n"
            "import atreeviewer.core as core\n"
            "from atreeviewer.core.resource import AtreeResource\n"
            "print('OK', atreeviewer.__version__, core.__name__)\n"
        )
        result = subprocess.run(
            [sys.executable, "-c", code],
            cwd=str(ROOT),
            env=dict(os.environ, PYTHONPATH=str(ROOT)),
            capture_output=True,
            timeout=120,
        )
        self.assertEqual(
            result.returncode, 0, result.stderr.decode("ascii", "replace")
        )
        self.assertIn(b"OK", result.stdout)

    def test_no_absolute_asset_paths_in_sources(self):
        # type: () -> None
        needle = "yoshino_cherry_01"
        offenders = []
        for path in self.owned_files():
            text = path.read_text(encoding="ascii")
            for line in text.splitlines():
                if needle in line and (":\\\\" in line or "C:/" in line.lower()):
                    offenders.append("%s: %s" % (path.name, line.strip()))
        self.assertEqual(offenders, [])


def main():
    # type: () -> int
    start = time.perf_counter()
    suite = unittest.defaultTestLoader.loadTestsFromModule(sys.modules[__name__])
    result = unittest.TextTestRunner(verbosity=2).run(suite)
    elapsed = time.perf_counter() - start
    print("")
    print("measured steps:")
    for label, seconds in sorted(_TIMINGS, key=lambda item: -item[1]):
        print("  %-48s %8.3f s" % (label, seconds))
    print("total test wall time: %.2f s (%d ms)" % (elapsed, round(elapsed * 1000.0)))
    # The suite budget is a contract: the whole core layer must be checkable often
    # enough that it stays in a developer's loop, so the wall clock is asserted, not
    # just reported.
    print(
        "SUMMARY ran=%d failures=%d errors=%d skipped=%d wall_ms=%d budget_ms=%d"
        % (
            result.testsRun,
            len(result.failures),
            len(result.errors),
            len(getattr(result, "skipped", [])),
            round(elapsed * 1000.0),
            round(SUITE_BUDGET_SECONDS * 1000.0),
        )
    )
    if elapsed >= SUITE_BUDGET_SECONDS:
        print("FAIL: the core suite must stay under %g s" % SUITE_BUDGET_SECONDS)
        return 1
    return 0 if result.wasSuccessful() else 1


if __name__ == "__main__":
    sys.exit(main())
