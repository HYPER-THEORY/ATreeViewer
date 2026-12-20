"""Synthetic .atree writer used by the ATreeViewer self tests.

Owner: dev5. This module is deliberately self contained: it imports only the
standard library and numpy, never ``atreeviewer.core``, so it stays usable while
the real parser lives on another branch and it doubles as an independent
cross check of contract section 2 (this writer and dev1's reader must agree on
every byte).

It writes format version 5. The layout is reproduced field for field from
``ARP/Source/AssemblyTree/Builder/AssemblyTreeResources.h`` and ``.cpp``
(``FileHeader`` with ``static_assert(sizeof(FileHeader) == 168)`` at line 106,
``PackedInstance`` == 52, ``PackedNode`` == 76, ``PackedRepresentation`` == 56
at header line 105, ``PackedBrick`` == 20). v3 and v4 are not written and not
read: the builder dropped them, so the fixture dropped them too. What that means
for this module:

* the header is 168 bytes and its first 116 offsets are unchanged from the
  version before; the array table is ``counts[11]`` at offset 120 (``ArrayIndex``,
  ``AssemblyTreeResources.cpp`` 40-53) and ends at 164. Bytes 164..168 are the
  struct's own alignment tail: the writer lays them down zero and says so.
* an instance record is a transform plus a max scale only. There is no source
  index any more: which representations a placement draws comes from the leaf
  nodes that name the instance, so ``add_instance`` takes a transform and
  nothing else, and the group a mesh representation and its voxel levels belong
  to is keyed by the mesh representation index.
* a representation row is 56 bytes and its kind is a ``type`` lane (0 mesh,
  1 voxel), not a flag bit. The mesh lanes and the voxel lanes share the record
  and the lane of the other kind is zero (header lines 82-105).
* mesh vertices and voxels share **one** attribute stream with **one** layout, so
  one ``attribute_offset``/``attribute_stride`` pair covers both kinds (header
  lines 79-80 and 101-103, ``getAttributeStride`` at 221-224): normal 4, tangent
  4 when present, color 4 always, then ``num_tex_coords`` UV sets of 4. The
  stream is concatenated in representation order with no gap.
* a node's voxel chain is ordered **fine to coarse**, LOD0 first (the voxel
  representation's lod_error is its voxel size, so that is non-decreasing lod_error).
  ``pack`` emits the chain in that order however the caller listed it and says
  so in the manifest, because the file has no other way to express the order.
  The shipped v5 bakes are **strictly** increasing along every span (measured
  over all four assets: 0 equal runs), so a tie is an unshipped shape here
  rather than the common one; ``chain_evidence`` still states the positional
  tie rule so a test can assert the rank instead of re-deriving it.
* a brick's ``vertex_offset`` is relative to its own representation's first voxel
  (header lines 131-133), so the first brick of every voxel row says 0.

What the generator can express:

* the 168 byte header with all eleven array counts;
* any material table (>= 3 materials, NUL terminated blob padded to 4 bytes);
* one attribute stream whose stride is 4 + 4*tangents + 4 + 4*uvs, so the
  formula at header line 223 is exercised for every tangent and UV-set
  combination the format allows (``num_tex_coords`` 0, 1, 2 and 4);
* voxel representations made of packed 4x4x4 bricks, including sparse masks, fully
  occupied masks, blockMax combinations from 1 to 4 and brick positions that
  cross the 19 bit sign boundary and the two word split of the Y component;
* local space voxel level chains listed coarse to fine or fine to coarse, which
  are always written fine to coarse, and assembly space proxies owned by BVH
  internal nodes;
* leaf instances with rotation plus anisotropic scale;
* multi segment material ranges for both meshes and voxels, tiling the row's
  triangles or bricks exactly;
* non trivial uv bias/scale decode infos;
* header build settings the shipped assets do not all use: ``has_tangents``,
  ``has_vertex_colors``, ``voxel_ndf`` 0 and 1, ``voxel_opacity`` 0 and 1,
  ``separable`` 0 and 1, and ``normal_precision`` other than -1;
* payload either raw (flags 0) or lz4 frame compressed when lz4 is importable.

Turning one knob never moves a byte another knob owns, and the honest
assets (``write_default_asset``, ``write_torture_asset``) are byte for byte what
they were before the knobs existed: every byte level defect fires after the clean
payload is packed, so a clean builder ANDs in nothing. ``FAULT_EXPECTATIONS``
says, per knob, whether the format calls the result corrupt (a reader must refuse
it) or legal (a reader must accept it); a third verdict, "unruled", is a knob no
doc and no gate answers, and its row carries what the shipped reader measured
instead of a demand. Several knobs are here precisely to prove a reader does NOT
refuse something legal.

Usage, one file per row::

    from tests.fixtures.synth_assets import write_fault_asset

    m = write_fault_asset(path, "tail_bytes")                 # +7 bytes after payload
    m = write_fault_asset(path, "unknown_flag_bits", bits=8)  # flags |= 0x8 at offset 12
    m = write_fault_asset(path, "descending_chain", nodes=[2])  # span of node 2 reversed
    m = write_fault_asset(path, "mask_bits_above_num_materials")  # legal, must read
    m = write_fault_asset(path, "attribute_stride_narrower_than_header")
    m = write_fault_asset(path, "attribute_stride_wider_than_header")   # same gate, other way
    m = write_fault_asset(path, "brick_vertex_offset_absolute")
    m = write_fault_asset(path, "first_brick_vertex_offset_nonzero")
    m = write_fault_asset(path, "material_range_does_not_tile")
    m = write_fault_asset(path, "material_index_past_names")
    m = write_fault_asset(path, "decode_info_index_past_table")
    m = write_fault_asset(path, "child0_out_of_range")
    m = write_fault_asset(path, "representation_count_past_payload")
    m = write_fault_asset(path, "coarse_tie")   # 1.0, 1.0 at the coarse end, legal
    m = write_fault_asset(path, "internal_two_levels")     # root span has 2 entries
    m = write_fault_asset(path, "single_instance_no_internal")  # one node, one instance

    m["faults"]["byte_edits"][0]["offset"]        # header or file offset of the edit
    m["faults"]["chain_deviations"][0]            # node record and span offsets, hex
    m["fault_expectation"]                        # one of FAULT_VERDICTS

Every knob composes with ``compress=True``, and a byte edit is recorded with the
value before and after, so a test can assert on the file rather than on the intent.

Published array names
---------------------

docs/NAMING.md rows A01, A02, A122 and A123 are landed, so this fixture publishes
one spelling only: slot 3 is ``voxel_representation_indices``, slot 4 is
``representations``, slot 10 is ``attributes``, and the node mesh lane is
``mesh_representation_index``. There is no switch and no second spelling, because a
retired word kept alive in the writer is a compat branch, and round 3 retires the
words with no transition. The two attribute arrays of the version before are one
array now, so the twelve word table is an eleven word table and slot 9 is
``bricks``. Every internal reference goes through the payload **slot numbers**
(``SLOT_REPRESENTATIONS`` and friends), never through those words, so a name here is
a label on a dict rather than an offset: the bytes are positional and renaming a
word moves no field (NAMING.md 1.5 W8). What the published words cover::

    manifest["counts"], read_back()["counts"], read_back()["ranges"]  follow ARRAY_NAMES
    manifest["arrays"]           keeps this module's own keys (PACK_KEYS), always
    manifest["nodes"][i]         one mesh lane key, in the A122 spelling
    the bytes                    unaffected by any of it

Public entry points:

    write_default_asset(path, compress=False, faults=None) -> dict   # in synth_assets
    write_torture_asset(path, compress=False) -> dict   # in synth_assets
    write_tie_asset(path, end=..., swap=...) -> dict     # in synth_assets
    write_branch_asset(path, **header_switches) -> dict  # in synth_assets
    write_shape_asset(path, internal_levels=..., only_leaf=..., internal_tie=...) -> dict
    write_bake_asset(path, archetypes=..., leaves=..., ladders=..., interleave=...) -> dict
    write_fault_asset(path, kind, ...) -> dict           # one knob at a time
    Faults(**knobs)                     # the knob set, passed to AtreeBuilder
    node_record(...) / mesh_row(...) / voxel_row(...) / decode_info_row(...)
                            # bare v5 rows for a caller that assembles its own arrays
    read_back(path) -> dict             # the fixture's own parser
    probe_read(path) -> dict            # a second reader, from the builder's layout alone
    verify_written(path, manifest)      # raises AssertionError with ASCII text
"""

from __future__ import annotations

import os
import struct
from typing import Dict, Iterable, List, Optional, Sequence, Tuple

import numpy as np

MAGIC = b"ATRE"
CONTAINER_VERSION = 2
FORMAT_VERSION = 5
FLAG_COMPRESSED = 1
HEADER_SIZE = 168
#: Bytes of the 168 byte header the v5 ``FileHeader`` actually fills: the eleven
#: counts end at 164 and the struct's 8 byte alignment pads the tail to 168. The
#: writer lays the four tail bytes down zero, which is what the builder's
#: ``FileHeader header = {};`` holds, and the reader does not gate on them.
HEADER_USED_BYTES = 164
HEADER_TAIL_BYTES = HEADER_SIZE - HEADER_USED_BYTES

BRICK_SIZE = 4
VOXELS_PER_BRICK = 64
BRICK_POSITION_BITS = 19
POSITION_MASK = (1 << BRICK_POSITION_BITS) - 1
SIGN_SHIFT = 32 - BRICK_POSITION_BITS
K_INVALID_INDEX = np.uint32(0xFFFFFFFF)
K_ROOT_PARENT_LOD_ERROR = np.float32(1e10)
#: ``PackedRepresentation::type`` (AssemblyTreeResources.h 84): the row says which
#: of the two kinds it is in its own u32 lane. The version before kept a flag bit
#: here, which is why the word changed: there is no bit left to ask about.
REPRESENTATION_TYPE_MESH = 0
REPRESENTATION_TYPE_VOXEL = 1
#: Bytes of each attribute of the one stream, mirroring the builder's
#: NormalBytes/TangentBytes/ColorBytes/UVBytes and ``getAttributeStride`` (h 221-224).
NORMAL_BYTES = 4
TANGENT_BYTES = 4
COLOR_BYTES = 4
UV_BYTES = 4
NORMAL_BITS = 8
UV_BITS = 16
MAX_UVS = 4

#: The reader's own ceiling on the material name blob (``core.container`` calls a
#: larger one "implausibly large"). The fixture repeats the number rather than import
#: it, so a fault asset can be built against it even when the product is not on the
#: path, and ``test_static_rules`` keeps the two spellings of the limit equal.
MAX_MATERIAL_NAME_BLOB = 1 << 24

#: How much of an LZ4 frame the ``compressed_flag_without_frame`` knob removes when the
#: container really is framed. A frame ends with an end mark, so cutting any tail bytes leaves
#: a stream that does not decode, which is the same answer the raw spelling gives for a
#: different reason: the claim and the payload disagree.
FRAME_TRUNCATE_BYTES = 8

#: The only two space words a v5 caller may name. v5 stores no space byte at all: the
#: reader derives it from which node class reaches a row (a leaf's rows are local, an
#: internal node's own proxy is assembly), so these words live in the fixture and the
#: tests, never in the container. A retired word therefore cannot be written into a
#: file; it can only be a caller mistake, and the builder refuses it on the spot.
SPACE_LOCAL = "local"
SPACE_ASSEMBLY = "assembly"
SPACE_TOKENS = (SPACE_LOCAL, SPACE_ASSEMBLY)
#: Spellings the format used before or outside v5. Kept here so a test can assert the
#: whole vocabulary at once, and so the builder's refusal can name what it rejected.
RETIRED_SPACE_TOKENS = ("world", "part", "model", "root", "global", "local_space", "assembly_space")

# The eleven payload arrays, in the order they are concatenated. ``ArrayIndex``
# (AssemblyTreeResources.cpp 40-53) states the order and ``kArrayCount`` the number;
# docs/NAMING.md A01/A02 retired the words at slots 3 and 4, and the rename has
# landed: ARRAY_NAMES below is the live spelling. Nothing in this module looks an
# array up by word, it uses the SLOT_* constants, so a future rename again moves one
# tuple and no byte.
SLOT_MATERIAL_NAMES = 0
SLOT_INSTANCES = 1
SLOT_NODES = 2
SLOT_VOXEL_REPRESENTATION_INDICES = 3
SLOT_REPRESENTATIONS = 4
SLOT_MATERIAL_RANGES = 5
SLOT_DECODE_INFOS = 6
SLOT_MESH_POSITIONS = 7
SLOT_MESH_INDICES = 8
SLOT_BRICKS = 9
SLOT_ATTRIBUTES = 10
ARRAY_COUNT = 11

#: The eleven slots in the words the format uses (NAMING.md rows A01, A02). The
#: order is the payload order; a word here is a dict label, so renaming one moves
#: no byte and no offset.
ARRAY_NAMES = (
    "material_names",
    "instances",
    "nodes",
    "voxel_representation_indices",
    "representations",
    "material_ranges",
    "decode_infos",
    "mesh_positions",
    "mesh_indices",
    "bricks",
    "attributes",
)
#: PackedNode's mesh lane, NAMING.md row A122. The label moves; offset 60 does not.
NODE_MESH_FIELD = "mesh_representation_index"

# The slot map is derived from the tuple, so a published name and its payload slot
# cannot drift apart.
ARRAY_NAME_SLOTS = {}
for _slot, _name in enumerate(ARRAY_NAMES):
    ARRAY_NAME_SLOTS[_name] = _slot
del _slot, _name


def array_slot(name):
    # type: (str) -> int
    """Payload slot of an array named as the format names it."""
    try:
        return ARRAY_NAME_SLOTS[name]
    except KeyError:
        raise KeyError(
            "unknown array name %r, the table is %s" % (name, list(ARRAY_NAMES))
        )


def array_name(slot):
    # type: (int) -> str
    """The name this fixture publishes for a payload slot."""
    return ARRAY_NAMES[int(slot)]


#: ``kElementSizes`` (AssemblyTreeResources.cpp 58-69): 1, 52, 76, 4, 56, 12, 64,
#: 12, 4, 20, 1. The attribute stream is bytes, so it weighs 1 per element and its
#: count is a byte count, exactly as the material blob's is.
ELEMENT_SIZES = (1, 52, 76, 4, 56, 12, 64, 12, 4, 20, 1)

# One entry per header field: name, struct format, byte offset. The writer packs
# from this table and read_back unpacks from it, and the assert below proves the
# table tiles [0, HEADER_SIZE) exactly, which is what the builder's
# static_assert(sizeof(FileHeader) == 168) says about the C++ struct: explicit
# 32 bit fields, no implicit padding, and the four alignment bytes that follow the
# eleven counts stated as a field so nothing in the 168 is unaccounted for.
HEADER_FIELDS = (
    ("magic", "4s", 0),
    ("container_version", "<I", 4),
    ("format_version", "<I", 8),
    ("flags", "<I", 12),
    ("payload_size", "<Q", 16),
    ("voxel_materials_mask", "<Q", 24),
    ("num_rays", "<I", 32),
    ("ray_backup", "<f", 36),
    ("separable", "<I", 40),
    ("voxel_ndf", "<I", 44),
    ("voxel_opacity", "<I", 48),
    ("normal_precision", "<i", 52),
    ("normal_bits", "<I", 56),
    ("uv_bits", "<I", 60),
    ("num_tex_coords", "<I", 64),
    ("has_tangents", "<I", 68),
    ("has_vertex_colors", "<I", 72),
    ("mesh_bounds_min", "<3f", 76),
    ("mesh_bounds_max", "<3f", 88),
    ("mesh_sphere", "<4f", 100),
    ("num_materials", "<I", 116),
    ("counts", "<11I", 120),
    ("header_tail", "<4s", 164),
)

HEADER_FIELD_OFFSETS = {name: offset for name, _fmt, offset in HEADER_FIELDS}
HEADER_FIELD_FORMATS = {name: fmt for name, fmt, _offset in HEADER_FIELDS}


def write_header_field(header: bytearray, name: str, *values) -> None:
    """Pack one header field, taking its format and offset from HEADER_FIELDS."""
    struct.pack_into(HEADER_FIELD_FORMATS[name], header, HEADER_FIELD_OFFSETS[name], *values)


def read_header_field(header: bytes, name: str):
    """Unpack one header field, the read side of write_header_field."""
    return struct.unpack_from(HEADER_FIELD_FORMATS[name], header, HEADER_FIELD_OFFSETS[name])


def _header_extent():
    """End of the header table, raising on any gap or overlap."""
    cursor = 0
    for name, fmt, offset in HEADER_FIELDS:
        if offset != cursor:
            raise RuntimeError(
                "header field %s starts at %d, the previous field ends at %d"
                % (name, offset, cursor)
            )
        cursor += struct.calcsize(fmt)
    return cursor


assert _header_extent() == HEADER_SIZE, "the header table must cover exactly 168 bytes"

# PackedInstance (AssemblyTreeResources.h 32-37): rows 0-2 of the part-to-assembly
# matrix plus the largest axis scale, 52 bytes, and nothing else. Which
# representations a placement draws comes from the leaf nodes that name it.
INSTANCE_DTYPE = np.dtype(
    [
        ("transform", "<f4", (3, 4)),
        ("max_scale", "<f4"),
    ],
)
#: PackedNode (AssemblyTreeResources.h 50-65): bounds, LOD sphere, the two error
#: lanes, the mip level, the two child lanes, the instance and mesh lanes and the
#: voxel span, 76 bytes. Node 0 is the root and the order is DFS preorder.
NODE_DTYPE = np.dtype(
    [
        ("bounds_min", "<f4", (3,)),
        ("bounds_max", "<f4", (3,)),
        ("lod_sphere", "<f4", (4,)),
        # lod_error: error of the node's coarsest representation, so of the last
        # entry of its voxel chain.
        ("lod_error", "<f4"),
        # parent_lod_error is PackedNode::parentMinError: the finest error among
        # the parent's representations, RootParentLODError (1e10) at the root.
        ("parent_lod_error", "<f4"),
        ("mip_level", "<u4"),
        ("child0", "<u4"),
        ("child1", "<u4"),
        ("instance_index", "<u4"),
        # PackedNode::meshRepresentationIndex in the NAMING spelling (A122): the
        # mesh representation this leaf draws, K_INVALID_INDEX for an internal node.
        (NODE_MESH_FIELD, "<u4"),
        # The chain at voxel_index_offset runs fine to coarse: LOD0 first, so the
        # lod_error of the named representations never decreases. The shipped v5
        # bakes never repeat one either, so equal errors are an unshipped shape.
        ("voxel_index_offset", "<u4"),
        ("voxel_index_count", "<u4"),
    ],
)
#: ``PackedRepresentation`` (AssemblyTreeResources.h 82-105): 56 bytes, fourteen
#: lanes, the kind in the first u32 and the attribute pair last. The mesh lanes and
#: the voxel lanes share the record and a row of one kind leaves the other kind's
#: lanes zero, so there is no voxel attribute pair to hold.
REPRESENTATION_DTYPE = np.dtype(
    [
        ("type", "<u4"),
        ("lod_error", "<f4"),
        ("decode_info_index", "<u4"),
        ("first_material_range", "<u4"),
        ("num_material_ranges", "<u4"),
        # Mesh payload.
        ("num_verts", "<u4"),
        ("position_offset", "<u4"),
        ("num_tris", "<u4"),
        ("index_offset", "<u4"),
        # Voxel payload.
        ("num_voxels", "<u4"),
        ("brick_offset", "<u4"),
        ("num_bricks", "<u4"),
        # Shared payload: one stream and one layout for both kinds (h 79-80).
        ("attribute_offset", "<u4"),
        ("attribute_stride", "<u4"),
    ],
)
MATERIAL_RANGE_DTYPE = np.dtype(
    [("first_element", "<u4"), ("num_elements", "<u4"), ("material_index", "<u4")]
)
DECODE_INFO_DTYPE = np.dtype(
    [("uv_scale", "<f4", (MAX_UVS, 2)), ("uv_bias", "<f4", (MAX_UVS, 2))]
)
BRICK_DTYPE = np.dtype(
    [
        ("voxel_mask", "<u4", (2,)),
        ("position_and_max", "<u4", (2,)),
        ("vertex_offset", "<u4"),
    ],
)

RECORD_DTYPES = {
    # Keyed by payload slot, not by name: NAMING.md A01/A02 changed two of the
    # eleven words and no slot number, so the dtype table never moved. There is
    # also one spelling to ask with: dtype_of("clusters") is refused by array_slot, which
    # accepts only names the published table holds, so a caller that
    # still speaks the retired word gets a sentence instead of another dtype. The two
    # attribute arrays of the version before are one array here, and a byte stream has no
    # record dtype, so this table covers six of the eleven slots.
    SLOT_INSTANCES: INSTANCE_DTYPE,
    SLOT_NODES: NODE_DTYPE,
    SLOT_REPRESENTATIONS: REPRESENTATION_DTYPE,
    SLOT_MATERIAL_RANGES: MATERIAL_RANGE_DTYPE,
    SLOT_DECODE_INFOS: DECODE_INFO_DTYPE,
    SLOT_BRICKS: BRICK_DTYPE,
}


def dtype_of(name):
    # type: (str) -> np.dtype
    """Record dtype of a named payload array, by slot through ARRAY_NAMES."""
    return RECORD_DTYPES[array_slot(name)]


# The builder static_asserts these widths (52, 76, 56, 12, 64, 20), and the
# payload length check in write() adds them up against ELEMENT_SIZES, so a drift
# between the dtype, the element table and the array names fails at import.
for _slot, _size in (
    (SLOT_INSTANCES, 52),
    (SLOT_NODES, 76),
    (SLOT_REPRESENTATIONS, 56),
    (SLOT_MATERIAL_RANGES, 12),
    (SLOT_DECODE_INFOS, 64),
    (SLOT_BRICKS, 20),
):
    _name = array_name(_slot)
    if RECORD_DTYPES[_slot].itemsize != _size:
        raise RuntimeError(
            "%s dtype is %d bytes, the builder layout requires %d"
            % (_name, RECORD_DTYPES[_slot].itemsize, _size)
        )
    if ELEMENT_SIZES[_slot] != _size:
        raise RuntimeError(
            "ELEMENT_SIZES gives slot %d (%s) a different width than its dtype"
            % (_slot, _name)
        )
    if array_slot(_name) != _slot:
        raise RuntimeError("array name %s does not resolve to slot %d" % (_name, _slot))


# -----------------------------------------------------------------------------
# bit helpers
# -----------------------------------------------------------------------------


def bitreverse32(value: int) -> int:
    """Reverse the 32 bits of ``value``; matches the C++ reverseBits32."""
    value &= 0xFFFFFFFF
    result = 0
    for _ in range(32):
        result = (result << 1) | (value & 1)
        value >>= 1
    return result


_BIT_REVERSE_BYTES = np.array(
    [int(bin(v)[:1:-1].ljust(8, "0"), 2) for v in range(256)], dtype=np.uint8
)


def bitreverse32_bulk(values):
    # type: (np.ndarray) -> np.ndarray
    """Vectorised ``bitreverse32`` over an array of u32, through a 256 entry table.

    A shipped bake packs close to two hundred thousand bricks, and a Python loop over
    ``bitreverse32`` costs more than the whole rest of the write, so the mask words go
    through this instead: reverse the bytes, then reverse the bits inside each byte.
    """
    words = np.ascontiguousarray(values, dtype=np.uint32).astype(np.uint64)
    out = np.zeros(words.shape, dtype=np.uint64)
    for shift in (0, 8, 16, 24):
        byte = ((words >> shift) & np.uint64(0xFF)).astype(np.uint8)
        out |= _BIT_REVERSE_BYTES[byte].astype(np.uint64) << np.uint64(24 - shift)
    return out.astype(np.uint32)


def voxel_bit_index(x: int, y: int, z: int) -> int:
    """Bit position of a voxel inside a brick mask: x | y << 2 | z << 4."""
    return (x & 3) | ((y & 3) << 2) | ((z & 3) << 4)


def mask_of_offsets(offsets: Iterable[Tuple[int, int, int]]) -> int:
    mask = 0
    for x, y, z in offsets:
        if not (0 <= x < BRICK_SIZE and 0 <= y < BRICK_SIZE and 0 <= z < BRICK_SIZE):
            raise ValueError("voxel offset (%d,%d,%d) is outside a 4x4x4 brick" % (x, y, z))
        mask |= 1 << voxel_bit_index(x, y, z)
    if mask == 0:
        raise ValueError("a brick needs at least one occupied voxel")
    return mask


def offsets_in_mask_order(mask: int) -> List[Tuple[int, int, int]]:
    """Occupied voxel coordinates ordered by ascending mask bit index."""
    out: List[Tuple[int, int, int]] = []
    for bit in range(VOXELS_PER_BRICK):
        if (mask >> bit) & 1:
            x = bit & 3
            y = (bit >> 2) & 3
            z = (bit >> 4) & 3
            out.append((x, y, z))
    return out


def block_bounds(mask: int) -> Tuple[int, int, int]:
    """Exclusive per axis upper bound of the occupied voxels, 1 to 4."""
    maxes = [0, 0, 0]
    for x, y, z in offsets_in_mask_order(mask):
        maxes[0] = max(maxes[0], x + 1)
        maxes[1] = max(maxes[1], y + 1)
        maxes[2] = max(maxes[2], z + 1)
    return (maxes[0], maxes[1], maxes[2])


def pack_brick(
    mask: int,
    position: Tuple[int, int, int],
    block_max: Tuple[int, int, int],
    vertex_offset: int,
) -> Tuple[int, int, int, int, int]:
    """Reproduce C++ packBrick, returning the five u32 words of one brick."""
    for axis in range(3):
        limit = 1 << (BRICK_POSITION_BITS - 1)
        if not (-limit <= position[axis] <= limit - 1):
            raise ValueError(
                "brick position %d does not fit %d signed bits" % (position[axis], BRICK_POSITION_BITS)
            )
        if not (1 <= block_max[axis] <= BRICK_SIZE):
            raise ValueError("blockMax must be in 1..4, got %d" % block_max[axis])
    low = (
        ((block_max[0] - 1) & 3)
        | (((block_max[1] - 1) & 3) << 2)
        | (((block_max[2] - 1) & 3) << 4)
        | ((position[0] & POSITION_MASK) << 6)
        | ((position[1] & POSITION_MASK) << 25)
    ) & 0xFFFFFFFF
    high = (((position[1] & POSITION_MASK) >> 7) | ((position[2] & POSITION_MASK) << 12)) & 0xFFFFFFFF
    return (
        bitreverse32((mask >> 32) & 0xFFFFFFFF),
        bitreverse32(mask & 0xFFFFFFFF),
        low,
        high,
        vertex_offset & 0xFFFFFFFF,
    )


def pack_bricks_bulk(masks, positions, block_maxes, vertex_offsets):
    # type: (np.ndarray, np.ndarray, np.ndarray, np.ndarray) -> np.ndarray
    """``pack_brick`` for a whole row of bricks at once, as an (n, 5) uint32 array.

    A shipped bake holds close to two hundred thousand bricks and the selftest budget is
    seconds, so the bit layout is stated here in numpy rather than in a Python loop. The
    arithmetic is the same lane for lane, including the two word split of the Y coordinate.
    """
    mask = np.asarray(masks, dtype=np.uint64).reshape(-1)
    pos = np.asarray(positions, dtype=np.int64).reshape(-1, 3)
    bmax = np.asarray(block_maxes, dtype=np.int64).reshape(-1, 3)
    offsets = np.asarray(vertex_offsets, dtype=np.uint32).reshape(-1)
    if not len(pos) == len(bmax) == len(mask) == len(offsets):
        raise ValueError("brick arrays have different lengths")
    pm = np.uint64(POSITION_MASK)
    x = (pos[:, 0].astype(np.uint64)) & pm
    y = (pos[:, 1].astype(np.uint64)) & pm
    z = (pos[:, 2].astype(np.uint64)) & pm
    for axis in range(3):
        limit = 1 << (BRICK_POSITION_BITS - 1)
        bad = (pos[:, axis] < -limit) | (pos[:, axis] > limit - 1)
        if bad.any():
            raise ValueError(
                "brick position %d does not fit %d signed bits" % (int(pos[bad][0][axis]), BRICK_POSITION_BITS)
            )
        out_of_range = (bmax[:, axis] < 1) | (bmax[:, axis] > BRICK_SIZE)
        if out_of_range.any():
            raise ValueError("blockMax must be in 1..4, got %d" % int(bmax[out_of_range][0][axis]))
    low = (
        ((bmax[:, 0] - 1) & 3).astype(np.uint64)
        | ((((bmax[:, 1] - 1) & 3).astype(np.uint64)) << np.uint64(2))
        | ((((bmax[:, 2] - 1) & 3).astype(np.uint64)) << np.uint64(4))
        | (x << np.uint64(6))
        | (y << np.uint64(25))
    ) & np.uint64(0xFFFFFFFF)
    high = ((y >> np.uint64(7)) | (z << np.uint64(12))) & np.uint64(0xFFFFFFFF)
    words = np.empty((len(mask), 5), dtype=np.uint32)
    words[:, 0] = bitreverse32_bulk(((mask >> np.uint64(32)) & np.uint64(0xFFFFFFFF)).astype(np.uint32))
    words[:, 1] = bitreverse32_bulk((mask & np.uint64(0xFFFFFFFF)).astype(np.uint32))
    words[:, 2] = low.astype(np.uint32)
    words[:, 3] = high.astype(np.uint32)
    words[:, 4] = offsets
    return words


_BIT_COUNT = np.array([bin(i).count("1") for i in range(256)], dtype=np.int64)

#: A brick's 64 occupancy bits as a (z, y, x) grid: the bit index is x | y << 2 | z << 4,
#: which is exactly what ``np.arange(64).reshape(4, 4, 4)`` lays out (h 125-133).
_BRICK_BIT_GRID = np.arange(64, dtype=np.uint64).reshape(4, 4, 4)


def popcount_bulk(values):
    # type: (np.ndarray) -> np.ndarray
    """Number of set bits per element, as int64, through a 256 entry byte table."""
    arr = np.asarray(values, dtype=np.uint64).reshape(-1)
    out = np.zeros(len(arr), dtype=np.int64)
    for shift in range(8):
        byte = ((arr >> np.uint64(8 * shift)) & np.uint64(0xFF)).astype(np.uint8)
        out += _BIT_COUNT[byte]
    return out


def brick_occupied_extents(masks):
    # type: (np.ndarray) -> Tuple[np.ndarray, np.ndarray]
    """Per brick, the lowest and highest occupied voxel coordinate on each axis.

    The extents are what a box around a voxel row needs: the row occupies
    ``position + offset`` for every set bit, and the three axis projections of the mask are
    three ``any`` reductions of the same (n, 4, 4, 4) bit grid.
    """
    arr = np.asarray(masks, dtype=np.uint64).reshape(-1)
    bits = ((arr[:, None, None, None] >> _BRICK_BIT_GRID) & np.uint64(1)).astype(bool)
    present = (
        bits.any(axis=(1, 2)),
        bits.any(axis=(1, 3)),
        bits.any(axis=(2, 3)),
    )
    low = np.stack([np.argmax(p, axis=1) for p in present], axis=1)
    high = np.stack([3 - np.argmax(p[:, ::-1], axis=1) for p in present], axis=1)
    return low, high


def brick_offsets_bulk(masks):
    # type: (np.ndarray) -> List[List[Tuple[int, int, int]]]
    """Per brick, its occupied voxel coordinates in ascending mask bit order.

    The bulk twin of ``offsets_in_mask_order``, and it answers the same question the
    decoder does: a voxel's rank inside its brick is its bit position, so the order of
    this list is the order of the brick's records in the attribute stream. One bit grid
    and one ``argwhere`` cover the row, which keeps a brick heavy asset inside the
    selftest budget.
    """
    arr = np.asarray(masks, dtype=np.uint64).reshape(-1)
    out = [[] for _ in range(len(arr))]
    if not len(arr):
        return out
    bits = ((arr[:, None, None, None] >> _BRICK_BIT_GRID) & np.uint64(1)).astype(bool)
    for brick, z, y, x in np.argwhere(bits).tolist():
        out[int(brick)].append((int(x), int(y), int(z)))
    return out


def brick_words_to_records(words):
    """An (n, 5) uint32 word array as an (n,) array of ``PackedBrick`` records."""
    out = np.zeros((len(words),), dtype=BRICK_DTYPE)
    if len(words):
        block = np.ascontiguousarray(words, dtype=np.uint32).reshape(-1, 5)
        out["voxel_mask"] = block[:, 0:2]
        out["position_and_max"] = block[:, 2:4]
        out["vertex_offset"] = block[:, 4]
    return out


def brick_records_to_words(records):
    # type: (np.ndarray) -> np.ndarray
    """The read side of ``brick_words_to_records``, for a table that came off a file."""
    out = np.zeros((len(records), 5), dtype=np.uint32)
    if len(records):
        out[:, 0] = records["voxel_mask"][:, 0]
        out[:, 1] = records["voxel_mask"][:, 1]
        out[:, 2] = records["position_and_max"][:, 0]
        out[:, 3] = records["position_and_max"][:, 1]
        out[:, 4] = records["vertex_offset"]
    return out


def unpack_brick_words(words: Sequence[int]) -> Dict[str, object]:
    """Independent decode of one packed brick, used by read_back."""
    mask = (bitreverse32(int(words[0])) << 32) | bitreverse32(int(words[1]))
    low = int(words[2]) & 0xFFFFFFFF
    high = int(words[3]) & 0xFFFFFFFF
    bx = (low & 3) + 1
    by = ((low >> 2) & 3) + 1
    bz = ((low >> 4) & 3) + 1
    x = (low >> 6) & POSITION_MASK
    y = ((low >> 25) | (high << 7)) & POSITION_MASK
    z = (high >> 12) & POSITION_MASK
    return {
        "mask": mask,
        "position": (_sign19(x), _sign19(y), _sign19(z)),
        "block_max": (bx, by, bz),
        "vertex_offset": int(words[4]),
    }


def _sign19(value: int) -> int:
    """Sign extend a 19 bit field the way the C++ int32 shift pair does."""
    shifted = (int(value) << SIGN_SHIFT) & 0xFFFFFFFF
    signed = shifted - 0x100000000 if shifted >= 0x80000000 else shifted
    return signed >> SIGN_SHIFT


# -----------------------------------------------------------------------------
# attribute quantization
# -----------------------------------------------------------------------------


def octahedron_encode(normal: Sequence[float]) -> Tuple[int, int]:
    """Inverse of octahedronDecode for 8 bits, nearest quantization."""
    n = np.asarray(normal, dtype=np.float64)
    length = float(np.sqrt(np.dot(n, n)))
    if length <= 0.0:
        return (0, 0)
    n = n / length
    total = abs(n[0]) + abs(n[1]) + abs(n[2])
    fx = float(n[0]) / total
    fy = float(n[1]) / total
    if n[2] < 0.0:
        afx = abs(fx)
        afy = abs(fy)
        fx = (1.0 - afy) if fx >= 0.0 else (afy - 1.0)
        fy = (1.0 - afx) if fy >= 0.0 else (afx - 1.0)
    qmax = (1 << NORMAL_BITS) - 1
    ix = int(np.floor((fx + 1.0) * 0.5 * qmax + 0.5))
    iy = int(np.floor((fy + 1.0) * 0.5 * qmax + 0.5))
    return (min(qmax, max(0, ix)), min(qmax, max(0, iy)))


def octahedron_decode_xy(x: float, y: float, bits: int = NORMAL_BITS) -> np.ndarray:
    """Reference decode kept here so the round trip is verifiable alone."""
    qmax = float((1 << bits) - 1)
    fx = float(x) * (2.0 / qmax) - 1.0
    fy = float(y) * (2.0 / qmax) - 1.0
    fz = 1.0 - abs(fx) - abs(fy)
    t = min(max(-fz, 0.0), 1.0)
    fx += -t if fx >= 0.0 else t
    fy += -t if fy >= 0.0 else t
    n = np.array([fx, fy, fz], dtype=np.float32)
    length = float(np.sqrt(np.dot(n, n)))
    if length > 0.0:
        n = n / np.float32(length)
    return n


def quantize_uv(value: float, bias: float, scale: float) -> int:
    if not scale > 0.0:
        return 0
    q = math_floor((float(value) - float(bias)) / float(scale) + 0.5)
    return int(min(65535, max(0, q)))


def math_floor(value: float) -> int:
    import math

    if value != value:
        return 0
    return int(math.floor(value))


def quantize_uv_bulk(values, bias: float, scale: float) -> np.ndarray:
    # type: (np.ndarray, float, float) -> np.ndarray
    """``quantize_uv`` over an array, with the same zero scale answer."""
    out = np.zeros(len(np.asarray(values).reshape(-1)), dtype=np.uint16)
    if not float(scale) > 0.0:
        return out
    q = np.floor((np.asarray(values, dtype=np.float64).reshape(-1) - float(bias)) / float(scale) + 0.5)
    return np.clip(q, 0, 65535).astype(np.uint16)


def unquantize_uv(q: int, bias: float, scale: float) -> float:
    return float(bias) + float(q) * float(scale)


# -----------------------------------------------------------------------------
# deterministic pseudo random attribute source
# -----------------------------------------------------------------------------


def _mix(index: int, salt: int) -> float:
    value = (int(index) * 2654435761) ^ (int(salt) * 40503)
    value &= 0xFFFFFFFF
    value ^= value >> 15
    value = (value * 2246822519) & 0xFFFFFFFF
    value ^= value >> 13
    return (value & 0xFFFFFF) / float(0xFFFFFF)


def _unit_vector(index: int, salt: int) -> np.ndarray:
    x = _mix(index, salt * 3 + 1) * 2.0 - 1.0
    y = _mix(index, salt * 3 + 2) * 2.0 - 1.0
    z = _mix(index, salt * 3 + 3) * 2.0 - 1.0
    v = np.array([x, y, z], dtype=np.float64)
    length = float(np.sqrt(np.dot(v, v)))
    if length < 1e-6:
        return np.array([0.0, 1.0, 0.0], dtype=np.float64)
    return v / length


def _mix_bulk(indices, salt: int) -> np.ndarray:
    # type: (np.ndarray, int) -> np.ndarray
    """``_mix`` over an array of indices, in uint64 lanes masked to 32 bits.

    The scalar hash keeps its exact arithmetic: a XOR and a mask are bitwise, so masking
    each product before the XOR gives the same low 32 bits, which is all the scalar
    version returns. A shipped bake encodes several million vertices, and this is the
    difference between writing one in a few seconds and writing it in a few minutes.
    """
    mask = np.uint64(0xFFFFFFFF)
    value = (
        (np.asarray(indices, dtype=np.uint64) * np.uint64(2654435761))
        ^ np.uint64((int(salt) * 40503) & 0xFFFFFFFF)
    ) & mask
    value ^= value >> np.uint64(15)
    value = (value * np.uint64(2246822519)) & mask
    value ^= value >> np.uint64(13)
    return (value & np.uint64(0xFFFFFF)).astype(np.float64) / float(0xFFFFFF)


def _unit_vector_bulk(indices, salt: int) -> np.ndarray:
    # type: (np.ndarray, int) -> np.ndarray
    """``_unit_vector`` for many indices at once, one row per vector."""
    base = np.stack(
        [
            _mix_bulk(indices, salt * 3 + 1) * 2.0 - 1.0,
            _mix_bulk(indices, salt * 3 + 2) * 2.0 - 1.0,
            _mix_bulk(indices, salt * 3 + 3) * 2.0 - 1.0,
        ],
        axis=1,
    )
    length = np.sqrt((base * base).sum(axis=1))
    fallback = np.array([0.0, 1.0, 0.0], dtype=np.float64)
    out = base / np.where(length >= 1e-6, length, 1.0)[:, None]
    short = length < 1e-6
    if short.any():
        out[short] = fallback
    return out


def octahedron_encode_bulk(normals) -> np.ndarray:
    # type: (np.ndarray) -> np.ndarray
    """``octahedron_encode`` for an (n, 3) array, returning two uint8 columns."""
    n = np.asarray(normals, dtype=np.float64).reshape(-1, 3)
    out = np.zeros((len(n), 2), dtype=np.uint8)
    length = np.sqrt((n * n).sum(axis=1))
    live = length > 0.0
    if not live.any():
        return out
    m = n[live] / length[live][:, None]
    total = np.abs(m[:, 0]) + np.abs(m[:, 1]) + np.abs(m[:, 2])
    fx = m[:, 0] / total
    fy = m[:, 1] / total
    lower = m[:, 2] < 0.0
    if lower.any():
        afx = np.abs(fx[lower])
        afy = np.abs(fy[lower])
        fx[lower] = np.where(fx[lower] >= 0.0, 1.0 - afy, afy - 1.0)
        fy[lower] = np.where(fy[lower] >= 0.0, 1.0 - afx, afx - 1.0)
    qmax = (1 << NORMAL_BITS) - 1
    ix = np.floor((fx + 1.0) * 0.5 * qmax + 0.5)
    iy = np.floor((fy + 1.0) * 0.5 * qmax + 0.5)
    rows = np.flatnonzero(live)
    out[rows, 0] = np.clip(ix, 0, qmax).astype(np.uint8)
    out[rows, 1] = np.clip(iy, 0, qmax).astype(np.uint8)
    return out


# -----------------------------------------------------------------------------
# specs
# -----------------------------------------------------------------------------


class BrickSpec(object):
    """One 4x4x4 brick: grid origin plus the occupied voxel coordinates."""

    def __init__(
        self,
        position: Tuple[int, int, int],
        offsets: Sequence[Tuple[int, int, int]],
        material: int = 0,
    ) -> None:
        self.position = (int(position[0]), int(position[1]), int(position[2]))
        self.offsets = sorted(set(tuple(int(v) for v in o) for o in offsets), key=lambda o: voxel_bit_index(*o))
        if not self.offsets:
            raise ValueError("brick has no occupied voxels")
        self.material = int(material)
        self.mask = mask_of_offsets(self.offsets)
        self.block_max = block_bounds(self.mask)
        self.ordered_offsets = offsets_in_mask_order(self.mask)
        if [tuple(o) for o in self.offsets] != [tuple(o) for o in self.ordered_offsets]:
            raise ValueError("brick offsets are not in ascending mask bit order")


class MeshSpec(object):
    """The geometry of one mesh representation.

    v3 callers named the source mesh a representation came from. v5 has no such
    record or on the instance, so ownership is stated where the format states it:
    by the leaf nodes that name this mesh representation, which is what
    ``AtreeBuilder.representations_of_instance`` reads back out of the node array.
    """

    def __init__(
        self,
        positions: Sequence[Sequence[float]],
        triangles: Sequence[Sequence[int]],
        material_per_tri: Sequence[int],
    ) -> None:
        self.positions = np.asarray(positions, dtype=np.float32).reshape(-1, 3)
        self.triangles = np.asarray(triangles, dtype=np.uint32).reshape(-1, 3)
        self.material_per_tri = [int(m) for m in material_per_tri]
        if len(self.material_per_tri) != len(self.triangles):
            raise ValueError("material_per_tri must name a material for every triangle")


class VoxelSpec(object):
    """One voxel row: the edge length and the bricks that hold its voxels.

    An empty brick list is a legal row, not a mistake. ``PackedRepresentation`` states a
    row's voxel count as the popcount sum over its bricks, so a row with no bricks has
    ``num_bricks = num_voxels = 0`` and no records in the attribute stream, which is what
    the shipped v5 bakes carry on branch rungs that voxelized to nothing. The reader
    decodes it to a ``Geometry`` with no vertices rather than refusing, so a fixture that
    wanted to hide the shape would have to invent a brick.
    """

    def __init__(self, lod_error: float, bricks: Sequence[BrickSpec]) -> None:
        if lod_error <= 0.0:
            raise ValueError("a voxel representation needs lod_error > 0")
        self.lod_error = float(lod_error)
        self.bricks = list(bricks)

    def is_empty(self) -> bool:
        """True when the row holds no brick, so no voxel and no attribute record."""
        return not self.bricks



# -----------------------------------------------------------------------------
# voxel chain order
# -----------------------------------------------------------------------------


def chain_lod_errors(chain: Sequence[int], voxel_specs: Sequence[Optional[VoxelSpec]]) -> List[float]:
    """The lod_error of every representation in a node chain, in the order given.

    Raises when the chain is not a chain of distinct voxel representations, which is the
    one thing the reader cannot recover: it would pick an LOD band that is not
    ordered by error. ``PackedNode::voxelIndexCount`` (AssemblyTreeResources.h 63)
    states that the stored order is fine to coarse, and the shipped v5 bakes hold a
    strictly increasing ``lod_error`` along every span, so a repeated error is legal
    arithmetic the builder never produces rather than the common case.
    """
    seen = set()
    errors: List[float] = []
    for entry in chain:
        index = int(entry)
        if index in seen:
            raise ValueError("a node names voxel representation %d twice" % index)
        seen.add(index)
        if not 0 <= index < len(voxel_specs) or voxel_specs[index] is None:
            raise ValueError("voxel chain entry %d is not a voxel representation" % index)
        errors.append(float(voxel_specs[index].lod_error))
    return errors


def order_voxel_chain(
    chain: Sequence[int], voxel_specs: Sequence[Optional[VoxelSpec]]
) -> List[int]:
    """A node's voxel representations as v5 stores them: fine to coarse, LOD0 first.

    A voxel representation's lod_error is its voxel size, so fine to coarse is
    non-decreasing lod_error. PackedNode::voxelIndexCount (AssemblyTreeResources.h 63)
    says the stored order is that one and the container has nothing else to say it
    with, so the writer fixes the order rather than trusting the caller's. Equal
    errors keep the caller's relative order: the rule is positional because the
    shipped v5 bakes hold no equal step anywhere to read the intent off.
    """
    entries = [int(v) for v in chain]
    errors = chain_lod_errors(entries, voxel_specs)
    order = sorted(
        range(len(entries)),
        key=lambda i: (errors[i], i),
    )
    return [entries[i] for i in order]


def chain_evidence(
    written: Sequence[int],
    requested: Sequence[int],
    voxel_specs: Sequence[Optional[VoxelSpec]],
) -> Dict[str, object]:
    """Everything a reader needs to prove what a stored voxel chain says.

    ``written`` is the order the bytes carry, ``requested`` the order the caller
    listed. The chain's LOD numbers are positions in ``written``, so they are a
    property of the file, not of the errors: two representations can share a lod_error and
    the format still calls the earlier stored one LOD n and the later one LOD n+1.

    The tie rule this documents (docs/CONTRACT.md 10.80) is: the coarsest of a set is the
    member with the greatest lod_error and the finest the member with the least, and on a
    tie the answer is the member with the **smallest LOD number**, i.e. the earliest
    stored entry of the tie group. ``finest_representation`` and ``coarsest_representation`` are
    that answer computed against the written order, so a test compares its reader to
    the fixture rather than re-deriving the rule a third time. No shipped v5 asset
    exercises it: the 5482 spans of the four bakes rise strictly (measured), so every
    tie row this fixture writes is a shape the format tolerates and the builder never
    produces.

    Returns::

        {"written", "requested", "lod_errors", "lod_numbers", "tie_groups",
         "finest_representation", "coarsest_representation", "monotonic", "direction"}

    A tie group is ``{"lod_error", "positions", "representations", "lod_numbers",
    "winner_representation", "winner_lod_number", "winner_by_representation_index",
    "loser_representations", "requested_positions"}``: the winner is the row at the smallest
    stored LOD number, and ``winner_by_representation_index`` is what a reader that ranks a
    tie by representation index answers instead, so a test can require the two to differ.
    """
    entries = [int(v) for v in written]
    wanted = [int(v) for v in requested]
    errors = [float(voxel_specs[i].lod_error) for i in entries] if entries else []
    ranks = {representation_index: position for position, representation_index in enumerate(entries)}
    groups: List[Dict[str, object]] = []
    position = 0
    while position < len(entries):
        run = [position]
        while run and run[-1] + 1 < len(entries) and errors[run[-1] + 1] == errors[position]:
            run.append(run[-1] + 1)
        if len(run) > 1:
            groups.append(
                {
                    "lod_error": errors[position],
                    "positions": list(run),
                    "representations": [entries[p] for p in run],
                    "lod_numbers": list(run),
                    # smallest LOD number of the group wins both the finest and the
                    # coarsest question, which is the whole content of the tie rule.
                    "winner_representation": entries[run[0]],
                    "winner_lod_number": run[0],
                    # The rival answer, recorded so a test can demand that the two differ
                    # rather than assume it: a reader that ranks a tie by representation
                    # index answers this row, and on a swapped span it is the other row.
                    "winner_by_representation_index": min(entries[p] for p in run),
                    "loser_representations": [entries[p] for p in run[1:]],
                    "requested_positions": {c: wanted.index(c) for c in entries[run[0] : run[-1] + 1]},
                }
            )
        position = run[-1] + 1
    finest = min(range(len(errors)), key=lambda i: (errors[i], i)) if errors else None
    coarsest = min(range(len(errors)), key=lambda i: (-errors[i], i)) if errors else None
    decreasing = any(b < a for a, b in zip(errors, errors[1:]))
    increasing = any(b > a for a, b in zip(errors, errors[1:]))
    if not entries:
        direction = "empty"
    elif len(entries) == 1:
        direction = "single"
    elif decreasing:
        direction = "descending"
    elif not increasing:
        direction = "flat"
    else:
        direction = "fine_to_coarse"
    return {
        "written": list(entries),
        "requested": list(wanted),
        "lod_errors": errors,
        "lod_numbers": {int(c): int(p) for c, p in ranks.items()},
        "tie_groups": groups,
        "tied": bool(groups),
        "finest_representation": None if finest is None else entries[finest],
        "coarsest_representation": None if coarsest is None else entries[coarsest],
        "monotonic": not decreasing,
        "direction": direction,
    }


# -----------------------------------------------------------------------------
# the same ladder facts, read off the bytes
# -----------------------------------------------------------------------------


def chain_facts(entries, error_of, is_voxel_of):
    # type: (Sequence[int], object, object) -> Dict[str, object]
    """chain_evidence for a chain that has already been written, whatever it names.

    ``chain_evidence`` answers from the voxel specs, so it can only describe a chain of
    voxel rows. A reference fault makes a span name a mesh row or a row past the table,
    and the interesting question is exactly then: what order do the bytes state. The two
    callables are the reader's own view of a row (its ``lod_error``, and whether the
    ``type`` lane says voxel), so the answer here is the answer a reader can reach.

    An equal ``lod_error`` run is a shape no shipped v5 bake holds: the 5482 spans of
    the four assets rise strictly, leaf and branch alike (measured), so a tie group
    only ever appears in a file this fixture was asked to bend.

    A row that does not exist has no error, so it is reported in ``missing_entries`` and
    skipped by the step rule rather than ranked: a gate that cannot read a value cannot
    compare it either, and saying so is what makes the difference between "the ladder is
    out of order" and "the row is not there" testable.
    """
    wanted = [int(v) for v in entries]
    errors: List[Optional[float]] = []
    kinds: List[Optional[str]] = []
    for entry in wanted:
        if error_of(entry) is None:
            errors.append(None)
            kinds.append(None)
            continue
        errors.append(float(error_of(entry)))
        kinds.append("voxel" if is_voxel_of(entry) else "mesh")
    groups: List[Dict[str, object]] = []
    position = 0
    while position < len(wanted):
        if errors[position] is None:
            position += 1
            continue
        run = [position]
        while (
            run[-1] + 1 < len(wanted)
            and errors[run[-1] + 1] is not None
            and errors[run[-1] + 1] == errors[position]
        ):
            run.append(run[-1] + 1)
        if len(run) > 1:
            groups.append(
                {
                    "lod_error": errors[position],
                    "positions": list(run),
                    "representations": [wanted[p] for p in run],
                    "kinds": [kinds[p] for p in run],
                    "winner_representation": wanted[run[0]],
                    "winner_lod_number": run[0],
                    # the rival answer of the byte side too, so a fault probe can demand
                    # that the ruling and an index ranking are different rows
                    "winner_by_representation_index": min(wanted[p] for p in run),
                    "loser_representations": [wanted[p] for p in run[1:]],
                }
            )
        position = run[-1] + 1
    ranked = [(p, e) for p, e in enumerate(errors) if e is not None]
    steps = []
    for (pa, ea), (pb, eb) in zip(ranked, ranked[1:]):
        steps.append({"from": pa, "to": pb, "from_error": ea, "to_error": eb, "falls": eb < ea})
    decreasing = [s for s in steps if s["falls"]]
    mesh_rows = [wanted[p] for p, k in enumerate(kinds) if k == "mesh"]
    voxel_rows = [wanted[p] for p, k in enumerate(kinds) if k == "voxel"]
    voxel_at = [(p, e) for p, e in ranked if kinds[p] == "voxel"]

    def pick(candidates, least):
        """The value rule, with the stored position breaking a tie, as 10.80 states it."""
        if not candidates:
            return None
        key = (lambda pe: (pe[1], pe[0])) if least else (lambda pe: (-pe[1], pe[0]))
        return wanted[min(candidates, key=key)[0]]

    return {
        "written": wanted,
        "kinds": kinds,
        "lod_errors": errors,
        "tie_groups": groups,
        "tied": bool(groups),
        "steps": steps,
        "monotonic": not decreasing,
        "descending_pairs": [[s["from"], s["to"]] for s in decreasing],
        # The two questions 10.79 and 10.81 separate, answered on the rows a node
        # actually reaches: the ladder including the mesh row, and its voxel-only end.
        "voxel_only": bool(voxel_rows) and not mesh_rows,
        "mesh_rows": mesh_rows,
        "missing_entries": [wanted[p] for p, k in enumerate(kinds) if k is None],
        # by_value is the ruling, by_position is what "first row" and "last row" answer,
        # and on a span whose mesh row was appended they are different rows. A test that
        # asserts only one of the two cannot tell those readers apart.
        "finest_voxel_by_value": pick(voxel_at, True),
        "coarsest_voxel_by_value": pick(voxel_at, False),
        "finest_by_position": wanted[0] if wanted else None,
        "coarsest_by_position": wanted[-1] if wanted else None,
        # The same pair restricted to the voxel rows, which is the comparison the shipped
        # ladder is measured by (docs/review/v4_truth.md 5 counts the nodes where these two
        # answers differ). ``coarsest_by_position`` is the mesh row on a bake span, so the
        # voxel-only spelling is the one that separates the two rules on a tie.
        "finest_voxel_by_position": voxel_rows[0] if voxel_rows else None,
        "coarsest_voxel_by_position": voxel_rows[-1] if voxel_rows else None,
        "voxel_rule_split": bool(voxel_rows) and (
            pick(voxel_at, True) != voxel_rows[0] or pick(voxel_at, False) != voxel_rows[-1]
        ),
        "ends_agree": (
            pick(voxel_at, True) == (wanted[0] if wanted else None)
            and pick(voxel_at, False) == (wanted[-1] if wanted else None)
        ),
    }


# -----------------------------------------------------------------------------
# fault knobs
# -----------------------------------------------------------------------------

#: Each knob the fixture can turn on, and whether the format calls the result
#: corrupt or legal. This is a statement about the reader's job, not about this
#: writer: a "refuse" row is what a rejection gate must reject, and an "accept" row
#: exists to prove a gate does not over-reject. FORMAT.md section 7 is the rule list
#: these come from, and every v5 row below is stated from the builder: the layout
#: laws are ``AssemblyTreeResources.h`` 82-105 and 125-141 and the encode pass in
#: ``Encode/AssemblyTreeEncode.cpp`` 654-745.
#:
#: The rows split into three families. The header and container rows (tail bytes,
#: flag bits, the frame claims, the name blob, the count table) are the version
#: independent ones and their gates are frozen in ``core.container``. The node
#: reference rows name a lane of a node record or a word of the index array. The
#: representation rows are new with v5: one 56 byte record, one attribute stream and
#: a brick vertex offset relative to its own row put five kinds of lie in places the
#: version before had no bytes for, and each of them is its own row here.
FAULT_EXPECTATIONS = {
    # header and file shape: corrupt
    "tail_bytes": "refuse",
    "unknown_flag_bits": "refuse",
    "descending_chain": "refuse",
    # a flags lane that claims a frame the file does not hold: the decode gate fires
    # before the byte count check, so this is a distinct refusal from tail_bytes
    "compressed_flag_without_frame": "refuse",
    # the same claim with a real frame under it: the stream starts as lz4 and never ends,
    # so the reader fails inside the decode rather than on bytes it did not expect
    "frame_truncated_payload": "refuse",
    # the four bytes after the count table are the struct's own alignment, stated by no
    # rule and read by no reader: unruled, and the row exists to catch a gate that starts
    # gating on it
    "header_tail_nonzero": "unruled",
    # header shape the format tolerates: legal, must still read
    "mask_bits_above_num_materials": "accept",
    # the name blob and the array table about it: three different reader gates, so
    # three assets. FORMAT.md 7 lists all three.
    "num_materials_past_blob": "refuse",
    "counts_claim_past_payload": "refuse",
    "name_blob_too_large": "refuse",
    # the array table lying about a row count instead of the blob: same sum rule, a
    # different lane of the eleven, and the v5 table has one fewer lane than the
    # version before, so which slot a test aims at is a v5 fact
    "representation_count_past_payload": "refuse",
    # node reference shape: corrupt at the row, whatever the rest of the file does
    "mesh_index_out_of_range": "refuse",
    "vci_span_past_array": "refuse",
    "vci_entry_out_of_range": "refuse",
    "vci_array_empty_but_claimed": "refuse",
    # the child lanes have the same shape of defect: a branch that names a node the
    # table does not hold, a branch whose two children are in the wrong order, and a
    # node that clears child0 while naming child1, which is neither of the two classes
    # the format has
    "child0_out_of_range": "refuse",
    "child_not_next_in_preorder": "refuse",
    "child1_before_child0": "refuse",
    "half_named_children": "refuse",
    # a row no node reaches: FORMAT.md 7 refuses it because no transform rule applies,
    # and core.model.space_name is where that answer comes from, on request rather than
    # at load. The asset is therefore loadable, which a test has to expect.
    "unreferenced_representation": "refuse",
    # one voxel row claimed by a leaf and by an internal node: two transforms, so the space is
    # ambiguous (docs/CONTRACT.md 10.86). Since stage 6 of container.validate_tree this is
    # answered on load, which is what the layer column of REFUSAL_TEXTS states.
    "space_claim_conflict": "refuse",
    # a leaf that names no mesh is a shape the format allows (the lane is optional,
    # K_INVALID is its absent marker) and that every selection rule branches on
    "leaf_without_mesh": "accept",
    # an empty span on a node: legal, and no shipped asset carries it on a leaf
    "empty_vci_span": "accept",
    # a span entry, or a mesh lane, that names a row of the other kind. FORMAT.md 7
    # does not list either condition and 8.1 only states what the builder writes, so no
    # ruling says refuse or accept: they are marked "unruled" and the measured answer
    # is published in FAULT_NOTES so the lead can turn them into a rule. A mesh row
    # dropped at the end of a span does get refused, by the ladder gate, because a mesh
    # row's lod_error is 0.0, and that is a coincidence of the values rather than a
    # kind check, which is what the two rows together are for.
    "vci_names_mesh_row": "unruled",
    "mesh_index_names_voxel_row": "unruled",
    # representation kind and lane exclusivity: v5 states the kind in its own u32 lane
    # (AssemblyTreeResources.h 84) and the payload of the other kind as zero, so a row
    # that says something else is broken bytes. Neither the format section nor any reader
    # validates the lane: ``AtreeResource.geometry`` asks only whether the type equals the
    # voxel constant, so a value that is neither 0 nor 1 takes the mesh path and the row
    # decodes with the lanes of the other kind. Unruled, and the measured answer is the
    # point of the row -- a gate that starts refusing it changes the ruling, either way.
    "representation_type_unknown": "unruled",
    "voxel_row_names_mesh_lanes": "unruled",
    # the one attribute stream: its stride is a formula over the header (h 221-224), and
    # the reader compares the row's claim with that formula for equality, so both
    # directions of disagreement are refused. The two rows are kept apart because a
    # reader that only ever rejects a short stride is the over-rejection this probe
    # catches: the wide one is just as unwritable, and it lands every field off its bytes.
    "attribute_stride_narrower_than_header": "refuse",
    "attribute_stride_wider_than_header": "refuse",
    # the stream is concatenated in representation order with no gap and the last row
    # ends it (``Encode/AssemblyTreeEncode.cpp`` 696, 725): a gap keeps every row
    # individually readable, so no rule says refuse and no gate can see it. Unruled.
    "attribute_stream_gap": "unruled",
    # the decode info table: v5 writes one row per representation, addressed by the row
    # number (h 86, encode 665), so a row naming a missing index is corrupt and a row
    # naming a live index that is not its own reads with someone else's UV range.
    "decode_info_index_past_table": "refuse",
    "decode_info_index_not_row": "unruled",
    # material ranges tile a row's elements (h 110, encode 585-593): the first run
    # starts at 0, the runs do not overlap and the last ends at the element count, and
    # every material index is a name the blob holds.
    "material_range_does_not_tile": "refuse",
    "material_range_first_element_not_zero": "refuse",
    "material_index_past_names": "refuse",
    # the mesh and brick ranges a row names have to fit the arrays they index into,
    # which is arithmetic the header makes checkable and the writer knows exactly
    "mesh_row_range_past_array": "refuse",
    "brick_row_range_past_array": "refuse",
    # brick vertex offsets are relative to their own representation's first voxel
    # (h 131-133): the first brick of a row says 0 and each later brick says the number
    # of voxels before it. The version before stored a global voxel index here, so both
    # spellings are on disk in that old shape and a reader has to answer v5.
    "brick_vertex_offset_absolute": "refuse",
    "first_brick_vertex_offset_nonzero": "refuse",
    # a voxel row whose error lane is 0: v5 says the lane is the voxel edge
    # (h 76-77), so the row asks for an infinitely fine grid, and the decoder of that row
    # is the place that answers -- the container reads the lane and does not judge it.
    "voxel_row_lod_error_zero": "refuse",
    # ladder shapes: a tie is legal under the non-decreasing rule the container
    # enforces, must still read, and the rank answer on it is positional. No shipped v5
    # asset carries one: the 5482 spans of the four bakes rise strictly.
    "coarse_tie": "accept",
    "fine_tie": "accept",
    "both_ties": "accept",
    "tie_stable_order": "accept",
    # tree shapes no shipped asset carries: legal, and they are what the selection
    # rules (internal node shows coarsest, leaf shows its mesh, meshless leaf shows
    # finest) actually branch on
    "internal_two_levels": "accept",
    "internal_no_levels": "accept",
    "single_instance_no_internal": "accept",
    # the parity shape of 10.80: an internal node whose coarsest two levels tie, so
    # the value rule and the "last row of the span" rule disagree on a branch node.
    # Legal, and unmeasurable on shipped assets, which hold one level per internal node.
    "internal_coarse_tie": "accept",
}

#: Knobs that live in Faults (bytes) versus knobs that live in the tree (shape).
BYTE_FAULTS = (
    "tail_bytes",
    "unknown_flag_bits",
    "descending_chain",
    "header_tail_nonzero",
    "mask_bits_above_num_materials",
    "compressed_flag_without_frame",
    "frame_truncated_payload",
    "num_materials_past_blob",

    "counts_claim_past_payload",
    "representation_count_past_payload",
    "name_blob_too_large",
    "mesh_index_out_of_range",
    "mesh_index_names_voxel_row",
    "vci_span_past_array",
    "vci_entry_out_of_range",
    "vci_names_mesh_row",
    "vci_array_empty_but_claimed",
    "child0_out_of_range",
    "child_not_next_in_preorder",
    "child1_before_child0",
    "half_named_children",
    "leaf_without_mesh",
    "empty_vci_span",
    "representation_type_unknown",
    "voxel_row_names_mesh_lanes",
    "attribute_stride_narrower_than_header",
    "attribute_stride_wider_than_header",
    "attribute_stream_gap",
    "decode_info_index_past_table",
    "decode_info_index_not_row",
    "material_range_does_not_tile",
    "material_range_first_element_not_zero",
    "material_index_past_names",
    "mesh_row_range_past_array",
    "brick_row_range_past_array",
    "brick_vertex_offset_absolute",
    "first_brick_vertex_offset_nonzero",
    "voxel_row_lod_error_zero",
)
SHAPE_FAULTS = tuple(k for k in FAULT_EXPECTATIONS if k not in BYTE_FAULTS)

#: The refusal a reject row must produce, as the (layer, message fragment) pair the
#: readers use today: "container" is ``core.container.read_container`` plus
#: ``array_views``, "model" is ``core.model.HierarchyIndex``, which is where the span
#: and space questions are actually answered, "resource" is ``core.resource``
#: decoding one representation and "decode" is ``core.decode``, which owns the
#: material range law. The last two answer lazily, on the call that asks a row for
#: its geometry, so the layer column is also the answer to "when". A test that only
#: asserts "it raised" cannot tell a gate that fired from a crash on the way there, and
#: docs/CONTRACT.md 10.82 freezes the fields of the ladder message, so the fixture
#: states the same text from the byte side instead of letting each test re-quote it.
#: ``(None, None)`` is an accepted shape, and "unruled" rows carry what was measured.
REFUSAL_TEXTS = {
    "tail_bytes": ("container", "trailing bytes past the array table"),
    "unknown_flag_bits": ("container", "unknown container flag bits"),
    "descending_chain": ("container", "is not stored fine to coarse"),
    "compressed_flag_without_frame": ("container", "lz4 payload decode failed"),
    "frame_truncated_payload": ("container", "lz4 payload decode failed"),
    "num_materials_past_blob": ("container", "exceeds the"),
    "counts_claim_past_payload": ("container", "does not match the array"),
    # The same sum gate as the row above, aimed at representation slot 4 of the eleven
    # instead of at the name blob slot. One sentence, two lanes of the count table.
    "representation_count_past_payload": ("container", "does not match the array"),
    "name_blob_too_large": ("container", "material name blob is implausibly large"),
    "mesh_index_out_of_range": ("container", "references mesh representation"),
    "vci_span_past_array": ("container", "is outside the voxel representation index array"),
    # The node child lanes are all answered by stage 1 of ``validate_tree``, on the same
    # node walk, in this order: the child0 bound, the pre-order position, the child1
    # bound, then the child1-after-child0 order. Four sentences, so four rows.
    "child0_out_of_range": ("container", "past the node count"),
    "child_not_next_in_preorder": ("container", "pre-order continuity puts it at"),
    "child1_before_child0": ("container", "which is not after its child0 subtree at"),
    "half_named_children": ("container", "neither a leaf nor a branch"),
    # Stage 6 of ``validate_tree`` folds both of these into the container's single node walk:
    # the span entry bounds and the shared claim used to be answered lazily by
    # ``core.model.HierarchyIndex`` while it built the owner tables, and they are now answered
    # on load. The texts are unchanged, which is the point of the merge: a caller that matched
    # the sentence still matches, and a caller that matched the layer has to be told the lazy
    # answer no longer gets there first.
    "vci_entry_out_of_range": ("container", "references voxel representation"),
    # A zero length index array is checked by validate_tree on the way in, so the span
    # message is a container answer even though the array is empty, which is the same
    # text vci_span_past_array uses; the rows differ in the bytes, not the gate.
    "vci_array_empty_but_claimed": ("container", "is outside the voxel representation index array"),
    "unreferenced_representation": ("model", "is not referenced by any node"),
    "space_claim_conflict": ("container", "so its space is ambiguous"),
    "vci_names_mesh_row": ("container", "is not stored fine to coarse"),
    "mesh_index_names_voxel_row": (None, None),
    "mask_bits_above_num_materials": (None, None),
    # The four bytes the header struct pads itself out with: no reader reads them, so no
    # gate can fire on them. An unruled row is only worth having if it also names the
    # place the refusal would otherwise come from, and here it is nowhere.
    "header_tail_nonzero": (None, None),
    # v5 representation rows. The layer and the fragment are both measured on the asset
    # the kind writes, so the row says where the shipped reader answers rather than where
    # a rule might. Four of these rows are unruled and carry ``(None, None)`` because the
    # reader answers nothing: the lane is read for equality against one constant, or it is
    # read by no gate at all, which is what their FAULT_NOTES line spells out.
    "representation_type_unknown": (None, None),
    "voxel_row_names_mesh_lanes": (None, None),
    "attribute_stride_narrower_than_header": ("resource", "declares an attribute stride of"),
    "attribute_stride_wider_than_header": ("resource", "declares an attribute stride of"),
    "attribute_stream_gap": (None, None),
    "decode_info_index_past_table": ("container", "past the decode info count"),
    "decode_info_index_not_row": (None, None),
    "material_range_does_not_tile": ("decode", "does not fit"),
    "material_range_first_element_not_zero": ("decode", "are not contiguous"),
    "material_index_past_names": ("decode", "names material"),
    "mesh_row_range_past_array": ("resource", "exceed the mesh index array"),
    "brick_row_range_past_array": ("resource", "exceed the brick array"),
    "brick_vertex_offset_absolute": ("resource", "of its mask order lands on row"),
    "first_brick_vertex_offset_nonzero": ("resource", "of its mask order lands on row"),
    "voxel_row_lod_error_zero": ("resource", "which is not a positive voxel edge"),
    "leaf_without_mesh": (None, None),
    "empty_vci_span": (None, None),
    "coarse_tie": (None, None),
    "fine_tie": (None, None),
    "both_ties": (None, None),
    "tie_stable_order": (None, None),
    "internal_two_levels": (None, None),
    "internal_no_levels": (None, None),
    "single_instance_no_internal": (None, None),
    "internal_coarse_tie": (None, None),
}

#: One line per row on what the row is for, so a reader of a failing test lands on the
#: ruling rather than guessing it from the knob name. Kept short and ASCII.
FAULT_NOTES = {
    "tail_bytes": "FORMAT.md 7, bytes after the eleven arrays; CONTRACT.md 10.88",
    "unknown_flag_bits": "FORMAT.md 7, only kFlagCompressed exists; CONTRACT.md 10.88",
    "descending_chain": "CONTRACT.md 10.82, message fields are frozen",
    "mask_bits_above_num_materials": "FORMAT.md 7 says explicitly NOT refused",
    "compressed_flag_without_frame": "an lz4 stream that fails to decode, FORMAT.md 7",
    "frame_truncated_payload": "a real frame with its end mark dropped, FORMAT.md 7",
    "num_materials_past_blob": "num_materials larger than the name blob, FORMAT.md 7",
    "counts_claim_past_payload": "a payload shorter than payload_size, FORMAT.md 7",
    "representation_count_past_payload": "the array table over-claims the 56 byte row lane",
    "name_blob_too_large": "the reader's implausible-blob ceiling, container MAX_MATERIAL_NAME_BLOB",
    "mesh_index_out_of_range": "mesh lane names a row past the representation table",
    "mesh_index_names_voxel_row": "mesh lane names a voxel row: unruled, measured as accepted",
    "vci_span_past_array": "a node whose voxel range runs outside the index array",
    "vci_entry_out_of_range": "an index entry past the representation table",
    "vci_names_mesh_row": "span entry names a mesh row: unruled, refused only by luck of the ladder",
    "vci_array_empty_but_claimed": "an empty index array some node still claims a range from",
    "child0_out_of_range": "a branch naming a child past the node count, container stage 1",
    "child_not_next_in_preorder": "a child that exists but not where the builder writes it",
    "child1_before_child0": "children out of order: child1 at or before child0",
    "half_named_children": "child0 cleared while child1 is named: no such node class exists",
    "leaf_without_mesh": "the mesh lane is K_INVALID on a leaf, legal and unshipped",
    "empty_vci_span": "a node with voxel_index_count 0, legal and unshipped on a leaf",
    "header_tail_nonzero": "bytes 164..168 are the header struct alignment, stated by no rule",
    "representation_type_unknown": "h 82-85 name two row kinds: unruled, measured as read as a mesh row",
    "voxel_row_names_mesh_lanes": "a voxel row with a triangle count: unruled, measured as accepted",
    "attribute_stride_narrower_than_header": "h 221-224 fix the stride, and the reader compares it exactly",
    "attribute_stride_wider_than_header": "the same equality gate from the other side, not a legal width",
    "attribute_stream_gap": "encode 696 and 725 concatenate with no gap; no reader counts the end",
    "decode_info_index_past_table": "h 86 addresses the table, and the row is past its end",
    "decode_info_index_not_row": "encode 665 writes the row number; the container only bounds it",
    "material_range_does_not_tile": "h 110 and encode 585-593: the runs cover each element once",
    "material_range_first_element_not_zero": "the first run of a row starts at element 0",
    "material_index_past_names": "a range whose material has no name in the blob",
    "mesh_row_range_past_array": "a mesh row whose position or index run leaves its array",
    "brick_row_range_past_array": "a voxel row whose brick run leaves the brick array",
    "brick_vertex_offset_absolute": "h 131-133 make the offset relative to the row, not the file",
    "first_brick_vertex_offset_nonzero": "no voxels precede a row's first brick, so it says 0",
    "voxel_row_lod_error_zero": "h 76-77 say the lane is the voxel edge, and the voxel decode says so too",
    "coarse_tie": "a repeated coarsest error, legal and never measured in the v5 bakes",
    "fine_tie": "a repeated finest error, legal and never measured in the v5 bakes",
    "both_ties": "both ends tied in one span",
    "tie_stable_order": "tied pair listed the other way round: the stored order is the caller's",
    "internal_two_levels": "an internal node with two proxies, the shape no shipped bake has",
    "internal_no_levels": "an internal node with no proxy at all",
    "single_instance_no_internal": "a one node tree: the root is the leaf",
    "internal_coarse_tie": "CONTRACT.md 10.80 parity: a tied coarsest end on a branch node",
    "unreferenced_representation": "FORMAT.md 7, refused on the space question, not at load",
    "space_claim_conflict": "CONTRACT.md 10.86, one row claimed by a leaf and an internal node",
}

#: The three verdicts a row can carry. A test that only knows accept/refuse should
#: skip "unruled" rows rather than assert them: they are the fixture reporting that the
#: format has not decided, which is a question for the lead, not a gate for a reader.
FAULT_VERDICTS = ("accept", "refuse", "unruled")

CHAIN_ORDER_MODES = ("fine_to_coarse", "as_listed", "reversed")

#: The three shapes of record edit the writer can evidence, in the ``kind`` spellings
#: ``_apply_record_faults`` emits. A reader of ``manifest["faults"]`` filters on these
#: rather than on a fault name, because one fault can edit a lane of any of the three.
RECORD_EDIT_KINDS = ("representation_field", "material_range_field", "brick_word")

#: How the archetypes of an asset are laid out in the representation array. The shipped
#: bake interleaves: an archetype writes its mesh row, then its voxel levels fine to
#: coarse, then the next archetype's mesh row (measured on all four bakes by
#: ``asset_layout``), and that is the only reason a mesh row id is not the archetype id.
#: "meshes_first" is the layout a table writer produces when it lays the two kinds down in
#: two passes, and it is kept as a case because v5 lets a reader answer "is this a mesh
#: row" from the ``type`` lane: a reader that answers it from a row id instead has to be
#: caught by the pair.
INTERLEAVE_MODES = ("bake_interleaved", "meshes_first")


def _check_space_token(space, kind):
    # type: (object, str) -> str
    """Refuse a space word v5 does not have, at the call that named it.

    The container stores no space lane, so an illegal word cannot reach a file: it can
    only be a caller that still speaks a retired vocabulary. Saying so here is what
    makes the retired word branch testable at all, and the message names both the word
    the caller used and the two the format has, which is the whole of 10.86's unknown
    space rule from the writer side.
    """
    if space in SPACE_TOKENS:
        return str(space)
    if isinstance(space, bytes):
        shown = space.decode("ascii", "replace")
    else:
        shown = str(space)
    raise ValueError(
        "unknown %s representation space %r: format 5 knows %s, and the retired words "
        "%s have no byte in the container to store them in"
        % (kind, shown, "/".join(SPACE_TOKENS), "/".join(RETIRED_SPACE_TOKENS))
    )


def _normalise_pairs(pairs, width, describes):
    # type: (Optional[Sequence[Sequence[object]]], int, str) -> List[Tuple[object, ...]]
    """List-of-tuples argument hygiene, so a fault target is checked at the call."""
    if pairs is None:
        return []
    out = []
    for entry in pairs:
        row = tuple(entry)
        if len(row) != width:
            raise ValueError("%s, got %r" % (describes, entry))
        out.append(row)
    return out


def _lane_number(value):
    # type: (object) -> object
    """A lane value as a JSON able number, so a manifest states the byte it wrote.

    A float lane (the representation's ``lod_error``) keeps its type, because a manifest
    reader that compares it to the file compares floats; an integer lane is an int.
    """
    if isinstance(value, (bool, np.bool_)):
        return int(value)
    if isinstance(value, (float, np.floating)):
        return float(value)
    return int(value)


def _row_is_mesh(rows, index, total=None):
    # type: (np.ndarray, int, Optional[int]) -> bool
    """True when representation row ``index`` names the mesh kind, bounds checked.

    v5 states the kind in the record's first lane rather than in a flag bit, so this is
    a comparison of ``type`` against REPRESENTATION_TYPE_MESH and not a bit test.
    """
    bound = len(rows) if total is None else int(total)
    return bool(
        0 <= int(index) < bound
        and int(rows[int(index)]["type"]) == REPRESENTATION_TYPE_MESH
    )


def _index_array_length(builder):
    # type: ("AtreeBuilder") -> int
    """How many words the voxel index array will hold for this tree."""
    total = 0
    for node in builder.nodes:
        total += len(order_voxel_chain(node["voxel_representations"], builder.voxel_specs))
    return total


#: Byte offset of each ``PackedMaterialRange`` lane inside its 12 byte record (h 108-113).
RANGE_FIELD_BYTES = {name: int(MATERIAL_RANGE_DTYPE.fields[name][1]) for name in MATERIAL_RANGE_DTYPE.names}
assert max(RANGE_FIELD_BYTES.values()) + 4 == MATERIAL_RANGE_DTYPE.itemsize
assert int(MATERIAL_RANGE_DTYPE.itemsize) == ELEMENT_SIZES[SLOT_MATERIAL_RANGES]


def _edit_record_lane(table, index, lane, value, dtype, field_bytes):
    # type: (np.ndarray, int, str, object, np.dtype, Dict[str, int]) -> Tuple[object, object, bytes]
    """Move one lane of one record of a structured payload table, and prove it landed.

    ``lod_error`` is the one float lane the fault kernel moves; every other lane in every
    table here is a u32, so the two spellings are the whole of the cast. Returns the clean
    value, the value the bytes now hold and the four packed bytes, which is the evidence a
    manifest quotes.
    """
    row = table[int(index)]
    float_lane = dtype.fields[str(lane)][0] == np.dtype("<f4")
    if float_lane:
        clean = float(row[lane])
        row[lane] = np.float32(value)
        landed = float(row[lane])
        if landed != float(np.float32(value)):
            raise RuntimeError("record field edit did not land on row %d lane %s" % (index, lane))
        return clean, landed, struct.pack("<f", landed)
    want = int(value) & 0xFFFFFFFF
    clean = int(row[lane])
    row[lane] = np.uint32(want)
    landed = int(row[lane])
    if landed != want:
        raise RuntimeError("record field edit did not land on row %d lane %s" % (index, lane))
    return clean, landed, struct.pack("<I", landed)


def _edit_brick_word(bricks, index, lane, sub, value):
    # type: (np.ndarray, int, str, int, int) -> Tuple[int, int, bytes]
    """Move one of the five u32 words of one brick, in place, with the same proof.

    Two of the ``PackedBrick`` lanes are a word pair and one is a single word, so the
    lane arrives as a name plus the byte of it the edit aims at: byte 0 or 4 inside
    ``voxel_mask`` and ``position_and_max``, byte 0 of ``vertex_offset``. The pair reads
    as an array and the single word as a scalar, which is the only difference below.
    """
    row = bricks[int(index)]
    words = row[str(lane)]
    slot = int(sub) // 4
    want = int(value) & 0xFFFFFFFF
    if np.ndim(words):
        clean = int(words[slot])
        words[slot] = np.uint32(want)
        landed = int(words[slot])
    else:
        clean = int(words)
        row[str(lane)] = np.uint32(want)
        landed = int(row[str(lane)])
    if landed != want:
        raise RuntimeError("brick word edit did not land on brick %d word %d" % (index, slot))
    return clean, landed, struct.pack("<I", landed)


def _record_edit_evidence(edit_kind, fault, ids, key, index, field, clean, landed, packed,
                          array_base, record, itemsize, lane_at, compress, context):
    # type: (str, Optional[str], Dict[str, object], str, int, str, object, object, bytes, int, int, int, int, bool, Dict[str, object]) -> Dict[str, object]
    """One manifest record for one lane edit: the byte, where it is, and what it now says.

    The payload offset is the useful coordinate for a compressed container, where the file
    holds a frame and no record sits at a fixed distance from the header; ``file_offset``
    is only stated for a raw payload, which is the case a test can open and compare.
    """
    base = int(array_base) + int(record) * int(itemsize)
    entry = {
        "kind": edit_kind,
        "fault": fault,
        key: int(index),
        "field": str(field),
        "clean_value": clean,
        "written_value": landed,
        "record_size": int(itemsize),
        "record_payload_offset": base,
        "record_file_offset": None if compress else HEADER_SIZE + base,
        "lane_offset_in_record": int(lane_at),
        "width": 4,
        "payload_offset": base + int(lane_at),
        "file_offset": None if compress else HEADER_SIZE + base + int(lane_at),
        "hex": packed.hex(),
    }
    entry.update(ids)
    entry.update(context)
    return entry


def _row_of_range(rows, range_index):
    # type: (np.ndarray, int) -> Optional[int]
    """Which representation row owns a material range, by its range lanes."""
    for index in range(len(rows)):
        first = int(rows[index]["first_material_range"])
        if first <= int(range_index) < first + int(rows[index]["num_material_ranges"]):
            return index
    return None


def _row_of_brick(rows, brick_index):
    # type: (np.ndarray, int) -> Optional[int]
    """Which voxel row owns a brick, by its brick range lanes."""
    for index in range(len(rows)):
        first = int(rows[index]["brick_offset"])
        if first <= int(brick_index) < first + int(rows[index]["num_bricks"]):
            return index
    return None


def _row_element_end(rows, index):
    # type: (np.ndarray, Optional[int]) -> Optional[int]
    """How many elements a row's ranges are supposed to tile: triangles or bricks."""
    if index is None:
        return None
    row = rows[int(index)]
    if int(row["type"]) == REPRESENTATION_TYPE_VOXEL:
        return int(row["num_bricks"])
    return int(row["num_tris"])


class Faults(object):
    """Named, individually switchable deviations from the honest v5 output.

    Every knob defaults to off, and knobs do not overlap: ``tail_bytes`` only ever
    touches bytes after the payload, ``unknown_flag_bits`` only the four flag bytes at
    header offset 12, ``mask_bits_above_num_materials`` only the eight mask bytes at
    offset 24, ``chain_order`` only the four bytes of one node's
    ``voxel_index_offset`` plus the entries it appends to the index array,
    ``node_fields`` only the one lane of one node record, ``index_words`` only the one
    word of the voxel index array, ``rep_fields`` only the one lane of one
    representation record, ``range_fields`` only the one lane of one material range,
    ``brick_words`` only the one word of one brick, ``attribute_pad_bytes`` only bytes
    appended to the attribute stream, ``counts_slot`` and ``counts_extra_bytes`` together
    only the one number of the array table, and ``header_tail_bytes`` only the four
    alignment bytes at offset 164. An honest asset is a ``Faults()`` and is byte for byte
    what it was before knobs existed.

    Each knob records what it did in ``manifest["faults"]`` with a byte offset, so a
    reader test asserts on the file rather than on the intent.
    """

    #: Node lanes a ``node_fields`` edit may move, with their struct format. Only u32
    #: lanes are listed: a float lane would be a different kind of defect and the
    #: bounds and LOD errors are the honest tree's own business.
    EDITABLE_NODE_LANES = (
        NODE_MESH_FIELD,
        "voxel_index_offset",
        "voxel_index_count",
        "instance_index",
        "child0",
        "child1",
    )

    #: The fourteen lanes of ``PackedRepresentation`` (AssemblyTreeResources.h 82-104),
    #: every one of which a v5 fault row moves on its own. ``lod_error`` is the single
    #: float lane; it is editable because a voxel row that says 0.0 asks for an
    #: infinitely fine grid, which no u32 edit can state.
    EDITABLE_REP_LANES = tuple(REPRESENTATION_DTYPE.names)

    #: ``PackedMaterialRange`` lanes (h 108-113): the tiling law is about the first two,
    #: the name table law is about the third.
    EDITABLE_RANGE_LANES = tuple(MATERIAL_RANGE_DTYPE.names)

    #: A brick is five u32 words in the order of ``PackedBrick`` (h 135-141). A
    #: ``brick_words`` entry names a word by index or by the word below.
    BRICK_WORD_NAMES = ("voxel_mask0", "voxel_mask1", "position_and_max0", "position_and_max1", "vertex_offset")

    #: The lane the edit kernel moves and the byte of that lane it moves: ``voxel_mask`` and
    #: ``position_and_max`` are two u32 words each, so a word of a brick is a name plus a
    #: sub-offset, and ``_edit_brick_word`` reads the name off the structured table.
    BRICK_WORD_BYTES = (
        ("voxel_mask", 0),
        ("voxel_mask", 4),
        ("position_and_max", 0),
        ("position_and_max", 4),
        ("vertex_offset", 0),
    )
    #: The same five words as byte offsets into the 24 byte brick record, which is what a
    #: manifest quotes so a reader can find the moved byte without the dtype.
    BRICK_WORD_AT = tuple(
        int(BRICK_DTYPE.fields[lane][1]) + int(sub) for lane, sub in BRICK_WORD_BYTES
    )
    #: The word index of ``vertex_offset``, for code that aims a brick edit at it. A caller may
    #: name the word; an edit the kind picks for itself has to arrive as the index the normalising
    #: constructor would have produced, because the edit kernel reads a word by position.
    VERTEX_OFFSET_WORD = BRICK_WORD_NAMES.index("vertex_offset")

    @classmethod
    def _brick_word(cls, word):
        # type: (object) -> int
        """Word index 0..4, from an index or from one of ``BRICK_WORD_NAMES``."""
        if isinstance(word, str) and word in cls.BRICK_WORD_NAMES:
            return cls.BRICK_WORD_NAMES.index(word)
        try:
            index = int(word)
        except (TypeError, ValueError):
            index = -1
        if not 0 <= index < len(cls.BRICK_WORD_NAMES):
            raise ValueError(
                "brick_words names word %r, which is not one of %s"
                % (word, list(cls.BRICK_WORD_NAMES))
            )
        return index

    def __init__(
        self,
        tail_bytes: int = 0,
        unknown_flag_bits: int = 0,
        mask_bits_above_num_materials: int = 0,
        chain_order: Optional[str] = None,
        chain_nodes: Optional[Sequence[int]] = None,
        node_fields: Optional[Sequence[Sequence[object]]] = None,
        index_words: Optional[Sequence[Sequence[int]]] = None,
        rep_fields: Optional[Sequence[Sequence[object]]] = None,
        range_fields: Optional[Sequence[Sequence[object]]] = None,
        brick_words: Optional[Sequence[Sequence[object]]] = None,
        attribute_pad_bytes: int = 0,
        counts_slot: int = SLOT_MATERIAL_NAMES,
        header_tail_bytes: int = 0,
        compressed_flag_without_frame: bool = False,
        frame_truncated_bytes: int = 0,
        num_materials_extra: int = 0,
        counts_extra_bytes: int = 0,
        name_blob_claims_too_large: bool = False,
        kind: Optional[str] = None,
    ) -> None:
        if kind is not None and kind not in FAULT_EXPECTATIONS:
            raise ValueError("unknown fault %r, the knobs are %s" % (kind, sorted(FAULT_EXPECTATIONS)))
        if tail_bytes < 0 or tail_bytes > 4096:
            raise ValueError("tail_bytes must be 0..4096, got %d" % tail_bytes)
        if unknown_flag_bits & FLAG_COMPRESSED:
            raise ValueError(
                "bit 0 of flags is compression, not an unknown bit; pass it with "
                "compressed_flag_without_frame or compress=True"
            )
        if unknown_flag_bits < 0 or unknown_flag_bits > 0xFFFFFFFF:
            raise ValueError("unknown_flag_bits must fit in the u32 flags field")
        if mask_bits_above_num_materials < 0 or mask_bits_above_num_materials > 16:
            raise ValueError("mask_bits_above_num_materials must be 0..16")
        if chain_order is not None and chain_order not in CHAIN_ORDER_MODES:
            raise ValueError(
                "chain_order must be one of %s, got %r" % (list(CHAIN_ORDER_MODES), chain_order)
            )
        self.tail_bytes = int(tail_bytes)
        self.unknown_flag_bits = int(unknown_flag_bits)
        self.mask_bits_above_num_materials = int(mask_bits_above_num_materials)
        # None means "the honest fine to coarse order"; "as_listed" writes what the
        # caller passed (so a caller can lay a ladder out coarse to fine on purpose);
        # "reversed" writes the opposite of the honest order, which is a guaranteed
        # decreasing ladder on any chain of two or more distinct levels.
        self.chain_order = chain_order
        # Which nodes the order knob applies to: None is every node, which is how a
        # whole asset is made wrong; a list is how one node carries the defect while
        # every other chain stays legal.
        self.chain_nodes = None if chain_nodes is None else [int(n) for n in chain_nodes]
        # Reference faults: one lane of one node record, moved after the tree was
        # packed. Each entry is (node index, lane name, value), so the same asset can
        # carry a mesh lane that names nothing, a span that runs off the index array,
        # or a leaf that names no mesh at all.
        self.node_fields = _normalise_pairs(
            node_fields, 3, "node_fields entries are (node, lane, value)"
        )
        for index, lane, _value in self.node_fields:
            if lane not in self.EDITABLE_NODE_LANES:
                raise ValueError(
                    "node_fields cannot move lane %r, the editable u32 lanes are %s"
                    % (lane, list(self.EDITABLE_NODE_LANES))
                )
        # One word of the voxel index array, moved: how a span comes to name a mesh
        # row, or a row past the table, without changing the tree that was built.
        self.index_words = _normalise_pairs(
            index_words, 2, "index_words entries are (array position, value)"
        )
        # Record faults: the v5 families. One lane of one representation record, one lane
        # of one material range, one word of one brick. All three are applied to the
        # packed tables after the tree is built, so the defect is in the bytes and not in
        # the intention, and the same kind name resolves against a default tree or a bake
        # shaped one.
        self.rep_fields = _normalise_pairs(
            rep_fields, 3, "rep_fields entries are (representation, lane, value)"
        )
        for _index, lane, _value in self.rep_fields:
            if lane not in self.EDITABLE_REP_LANES:
                raise ValueError(
                    "rep_fields cannot move lane %r, a v5 representation record has %s"
                    % (lane, list(self.EDITABLE_REP_LANES))
                )
        self.range_fields = _normalise_pairs(
            range_fields, 3, "range_fields entries are (range, lane, value)"
        )
        for _index, lane, _value in self.range_fields:
            if lane not in self.EDITABLE_RANGE_LANES:
                raise ValueError(
                    "range_fields cannot move lane %r, a PackedMaterialRange has %s"
                    % (lane, list(self.EDITABLE_RANGE_LANES))
                )
        self.brick_word_edits = _normalise_pairs(
            brick_words, 3, "brick_words entries are (brick, word, value)"
        )
        self.brick_word_edits = [
            (int(b), self._brick_word(w), int(v)) for b, w, v in self.brick_word_edits
        ]
        # The attribute stream is one compact block: the bytes a row does not address
        # still count, so appending a tail of them breaks "the last row ends the stream"
        # while leaving every row individually readable.
        if attribute_pad_bytes < 0 or attribute_pad_bytes > 4096:
            raise ValueError("attribute_pad_bytes must be 0..4096")
        self.attribute_pad_bytes = int(attribute_pad_bytes)
        # Which of the eleven numbers a count claim moves. The default is slot 0, the name
        # blob, which is the slot a wrong count is easiest to see in; the representation slot is
        # the one a
        # v5 reader has to notice on its own, so the same knob aims at either.
        self.counts_slot = int(counts_slot)
        if not 0 <= self.counts_slot < ARRAY_COUNT:
            raise ValueError("counts_slot must be 0..%d" % (ARRAY_COUNT - 1))
        # The four bytes the header struct pads itself out with (h 53, sizeof
        # FileHeader == 168 with 164 used). The writer zeroes them; the knob makes them
        # not zero and nothing else.
        if header_tail_bytes < 0 or header_tail_bytes > 0xFFFFFFFF:
            raise ValueError("header_tail_bytes must fit in the four alignment bytes")
        self.header_tail_bytes = int(header_tail_bytes)
        # The flags lane claims an LZ4 frame the file does not hold. Distinct from
        # compress=True (which writes a real frame) and from unknown_flag_bits (which
        # sets a bit the format never defined), and it is the gate that has to answer.
        self.compressed_flag_without_frame = bool(compressed_flag_without_frame)
        # The framed spelling of the same claim: a real LZ4 frame with its end mark cut off,
        # which is how "the flags lane says compressed" can be a lie in a container that does
        # carry a frame. Only the builder knows which spelling applies, so it decides from
        # ``compress`` and records the one it wrote.
        if frame_truncated_bytes < 0 or frame_truncated_bytes > 4096:
            raise ValueError("frame_truncated_bytes must be 0..4096")
        self.frame_truncated_bytes = int(frame_truncated_bytes)
        # Header claims versus the bytes under them. Both leave the payload alone, so
        # what the reader trips on is the disagreement, not a truncated file.
        if num_materials_extra < 0 or num_materials_extra > 4096:
            raise ValueError("num_materials_extra must be 0..4096")
        self.num_materials_extra = int(num_materials_extra)
        if counts_extra_bytes < 0 or counts_extra_bytes > (1 << 20):
            raise ValueError("counts_extra_bytes must be 0..1048576")
        self.counts_extra_bytes = int(counts_extra_bytes)
        self.name_blob_claims_too_large = bool(name_blob_claims_too_large)
        # Which FAULT_EXPECTATIONS row this knob set is asserting, so a manifest can
        # say "this file is the descending_chain case, expected refuse" instead of
        # making a test re-derive it from the knobs that happen to be on.
        self.kind = kind

    def __bool__(self) -> bool:
        return self.active() != {}

    def breaks_fixture_reader(self) -> bool:
        """True when the defect makes the fixture's own parser unusable.

        The knobs that move the array table or the payload encoding are the ones
        ``read_back`` reads its layout from. For those the self check compares the header
        bytes against the claim instead of walking the eleven arrays, and it says so rather
        than reporting a clean file.
        """
        return bool(
            self.counts_extra_bytes
            or self.name_blob_claims_too_large
            or self.compressed_flag_without_frame
            or self.frame_truncated_bytes
        )

    def expectation(self) -> str:
        """accept, refuse or unruled for this knob set, from FAULT_EXPECTATIONS."""
        if self.kind is not None:
            return FAULT_EXPECTATIONS[self.kind]
        active = self.active()
        if not active:
            return "accept"
        for knob in ("tail_bytes", "unknown_flag_bits", "compressed_flag_without_frame",
                     "frame_truncated_bytes",
                     "num_materials_extra", "counts_extra_bytes", "name_blob_claims_too_large"):
            if active.get(knob):
                return "refuse"
        if active.get("chain_order") == "reversed":
            return "refuse"
        # A reference fault is not one verdict: naming a row past the table is corrupt
        # and naming no mesh at all is legal, so the caller names the row it means.
        for knob in ("node_fields", "index_words", "rep_fields", "range_fields",
                     "brick_words", "header_tail_bytes"):
            if active.get(knob):
                raise ValueError(
                    "a record fault has no verdict of its own; pass kind= so the manifest "
                    "states which FAULT_EXPECTATIONS row this file is"
                )
        # "as_listed" is not a verdict on its own: whether writing the caller's order
        # verbatim is legal depends on that order, and chain_evidence says which.
        # mask_bits_above_num_materials is the one knob that is deliberately legal.
        return "accept"

    def refusal(self) -> Tuple[Optional[str], Optional[str]]:
        """(layer, message fragment) this knob set must produce, or (None, None).

        Only meaningful for a refuse row; a caller that asks on an accept row gets the
        table's own answer, which is (None, None). A row whose fragment is None states the
        layer that owes the answer without quoting a sentence, which is what a v5 data law
        with no shipped wording yet can offer.
        """
        kind = self.kind
        if kind is None:
            for knob, named in (
                ("tail_bytes", "tail_bytes"),
                ("unknown_flag_bits", "unknown_flag_bits"),
                ("frame_truncated_bytes", "frame_truncated_payload"),
                ("compressed_flag_without_frame", "compressed_flag_without_frame"),
                ("num_materials_extra", "num_materials_past_blob"),
                ("counts_extra_bytes", "counts_claim_past_payload"),
                ("name_blob_claims_too_large", "name_blob_too_large"),
                ("attribute_pad_bytes", "attribute_stream_gap"),
                ("header_tail_bytes", "header_tail_nonzero"),
            ):
                if getattr(self, knob):
                    kind = named
                    break
            if kind == "counts_claim_past_payload" and self.counts_slot == SLOT_REPRESENTATIONS:
                kind = "representation_count_past_payload"
        if kind is None and self.chain_order == "reversed":
            kind = "descending_chain"
        return REFUSAL_TEXTS.get(kind, (None, None)) if kind else (None, None)

    def active(self) -> Dict[str, object]:
        """The knobs that are on, by name."""
        out: Dict[str, object] = {}
        if self.tail_bytes:
            out["tail_bytes"] = self.tail_bytes
        if self.unknown_flag_bits:
            out["unknown_flag_bits"] = self.unknown_flag_bits
        if self.mask_bits_above_num_materials:
            out["mask_bits_above_num_materials"] = self.mask_bits_above_num_materials
        if self.chain_order is not None and self.chain_order != "fine_to_coarse":
            out["chain_order"] = self.chain_order
            out["chain_nodes"] = list(self.chain_nodes) if self.chain_nodes is not None else "all"
        if self.node_fields:
            out["node_fields"] = [[int(n), str(l), int(v)] for n, l, v in self.node_fields]
        if self.index_words:
            out["index_words"] = [[int(p), int(v)] for p, v in self.index_words]
        if self.rep_fields:
            out["rep_fields"] = [
                [int(i), str(l), _lane_number(v)] for i, l, v in self.rep_fields
            ]
        if self.range_fields:
            out["range_fields"] = [
                [int(i), str(l), _lane_number(v)] for i, l, v in self.range_fields
            ]
        if self.brick_word_edits:
            out["brick_words"] = [
                [int(b), self.BRICK_WORD_NAMES[w], int(v)] for b, w, v in self.brick_word_edits
            ]
        if self.attribute_pad_bytes:
            out["attribute_pad_bytes"] = self.attribute_pad_bytes
        if self.counts_extra_bytes:
            out["counts_extra_bytes"] = self.counts_extra_bytes
            out["counts_slot"] = self.counts_slot
            out["counts_array"] = ARRAY_NAMES[self.counts_slot]
        if self.header_tail_bytes:
            out["header_tail_bytes"] = self.header_tail_bytes
        if self.compressed_flag_without_frame:
            out["compressed_flag_without_frame"] = True
        if self.frame_truncated_bytes:
            # The framed spelling of the same claim: the flags lane says lz4 and the frame it
            # names stops short, so the payload the header promises is not in the file.
            out["frame_truncated_bytes"] = self.frame_truncated_bytes
        if self.num_materials_extra:
            out["num_materials_extra"] = self.num_materials_extra
        if self.name_blob_claims_too_large:
            out["name_blob_claims_too_large"] = True
        return out

    @classmethod
    def for_kind(cls, kind: str, **kw) -> "Faults":
        """The knob set behind one name of FAULT_EXPECTATIONS.

        Shape kinds (ties, internal level counts, the single instance tree) need no
        byte knob: their tree already is the case, and synth_assets builds it. The
        reference kinds need a tree to aim at, so they take ``node``/``row`` arguments
        and resolve them against the asset that is being written, which is why the
        resolution lives in ``resolve()`` rather than here.
        """
        if kind not in FAULT_EXPECTATIONS:
            raise ValueError(
                "unknown fault %r, the knobs are %s" % (kind, sorted(FAULT_EXPECTATIONS))
            )
        if kind == "tail_bytes":
            return cls(tail_bytes=int(kw.get("count", 7)), kind=kind)
        if kind == "unknown_flag_bits":
            return cls(unknown_flag_bits=int(kw.get("bits", 1 << 4)), kind=kind)
        if kind == "descending_chain":
            return cls(chain_order="reversed", chain_nodes=kw.get("nodes"), kind=kind)
        if kind == "mask_bits_above_num_materials":
            return cls(mask_bits_above_num_materials=int(kw.get("count", 2)), kind=kind)
        if kind == "compressed_flag_without_frame":
            return cls(compressed_flag_without_frame=True, kind=kind)
        if kind == "frame_truncated_payload":
            return cls(frame_truncated_bytes=int(kw.get("count", FRAME_TRUNCATE_BYTES)), kind=kind)
        if kind == "num_materials_past_blob":
            return cls(num_materials_extra=int(kw.get("count", 40)), kind=kind)
        if kind == "counts_claim_past_payload":
            return cls(counts_extra_bytes=int(kw.get("count", 64)), kind=kind)
        if kind == "representation_count_past_payload":
            # One row of the 56 byte table, claimed and not written: the same sum gate as
            # the blob claim, aimed at the lane v5 has and the version before did not.
            return cls(
                counts_slot=SLOT_REPRESENTATIONS,
                counts_extra_bytes=int(kw.get("count", 1)),
                kind=kind,
            )
        if kind == "name_blob_too_large":
            return cls(name_blob_claims_too_large=True, kind=kind)
        if kind == "attribute_stream_gap":
            return cls(attribute_pad_bytes=int(kw.get("count", 4)), kind=kind)
        if kind == "header_tail_nonzero":
            return cls(header_tail_bytes=int(kw.get("value", 0xA5A5A5A5)), kind=kind)
        # The reference faults name a lane of a node or a word of the index array, and
        # which node or word depends on the tree. A caller may pin them (node=, at=);
        # otherwise resolve() picks from the built asset, so the same kind name works on
        # the default tree and on the bake shaped one. The record faults name a lane of a
        # representation row, a material range or a brick, which are facts of the packed
        # tables, so resolve_records() picks those after pack().
        if kind in cls.NEEDS_TARGET:
            return cls(
                node_fields=kw.get("node_fields"),
                index_words=kw.get("index_words"),
                rep_fields=kw.get("rep_fields"),
                range_fields=kw.get("range_fields"),
                brick_words=kw.get("brick_words"),
                kind=kind,
            )
        return cls()

    #: Kinds whose defect is a reference in a node record or the index array.
    REFERENCE_KINDS = (
        "mesh_index_out_of_range",
        "mesh_index_names_voxel_row",
        "leaf_without_mesh",
        "empty_vci_span",
        "vci_span_past_array",
        "vci_entry_out_of_range",
        "vci_names_mesh_row",
        "vci_array_empty_but_claimed",
        "child0_out_of_range",
        "child_not_next_in_preorder",
        "child1_before_child0",
        "half_named_children",
    )

    #: Kinds whose defect is a lane of a representation record, a material range or a
    #: brick. Their target is a fact about the packed table rather than about the tree, so
    #: ``resolve_records`` fills them after ``pack()`` and before the payload is laid out.
    RECORD_KINDS = (
        "representation_type_unknown",
        "voxel_row_names_mesh_lanes",
        "attribute_stride_narrower_than_header",
        "attribute_stride_wider_than_header",
        "decode_info_index_past_table",
        "decode_info_index_not_row",
        "material_range_does_not_tile",
        "material_range_first_element_not_zero",
        "material_index_past_names",
        "mesh_row_range_past_array",
        "brick_row_range_past_array",
        "brick_vertex_offset_absolute",
        "first_brick_vertex_offset_nonzero",
        "voxel_row_lod_error_zero",
    )

    #: Every kind that needs a target picked from the asset, whatever the family.
    NEEDS_TARGET = REFERENCE_KINDS + RECORD_KINDS

    def resolve(self, builder: "AtreeBuilder") -> "Faults":
        """Fill in the target of a reference fault from the tree that was built.

        Returns self, edited. A caller that already passed node_fields or index_words
        gets them untouched: resolution only fills a gap, it never overrides an
        explicit target, because an explicit target is the assertion.
        """
        if self.kind not in self.REFERENCE_KINDS:
            return self
        rep_count = len(builder.mesh_specs)
        mesh_rows = [i for i, m in enumerate(builder.mesh_specs) if m is not None]
        voxel_rows = [i for i, v in enumerate(builder.voxel_specs) if v is not None]
        leaves = [
            i for i, n in enumerate(builder.nodes)
            if int(n["child0"]) == int(K_INVALID_INDEX)
        ]
        multi = [i for i in leaves if len(builder.nodes[i]["voxel_representations"]) >= 2]
        wanted = self.kind
        if wanted == "mesh_index_out_of_range":
            node = int(self._first_node(builder, "node_fields", leaves))
            if not self.node_fields:
                self.node_fields = [(node, NODE_MESH_FIELD, rep_count + 7)]
        elif wanted == "mesh_index_names_voxel_row":
            node = int(self._first_node(builder, "node_fields", leaves))
            if not self.node_fields:
                if not voxel_rows:
                    raise ValueError("%s needs a voxel row to name" % wanted)
                self.node_fields = [(node, NODE_MESH_FIELD, voxel_rows[0])]
        elif wanted == "leaf_without_mesh":
            node = int(self._first_node(builder, "node_fields", leaves))
            if not self.node_fields:
                self.node_fields = [(node, NODE_MESH_FIELD, int(K_INVALID_INDEX))]
        elif wanted == "empty_vci_span":
            node = int(self._first_node(builder, "node_fields", multi or leaves))
            if not self.node_fields:
                self.node_fields = [
                    (node, "voxel_index_offset", 0), (node, "voxel_index_count", 0)
                ]
        elif wanted == "vci_span_past_array":
            node = int(self._first_node(builder, "node_fields", leaves))
            if not self.node_fields:
                total = len(builder.chain_of_node(node))
                self.node_fields = [
                    (node, "voxel_index_offset", _index_array_length(builder) + 3),
                    (node, "voxel_index_count", max(total, 1)),
                ]
        elif wanted == "vci_entry_out_of_range":
            node = int(self._first_node(builder, "node_fields", leaves))
            if not self.index_words:
                span = builder.chain_span(node)
                if not span:
                    raise ValueError("%s needs a node with a non empty span" % wanted)
                self.index_words = [(span[0], int(K_INVALID_INDEX))]
        elif wanted == "vci_names_mesh_row":
            node = int(self._first_node(builder, "node_fields", multi or leaves))
            if not self.index_words:
                span = builder.chain_span(node)
                if len(span) < 2:
                    raise ValueError("%s needs a span of two entries to replace" % wanted)
                if not mesh_rows:
                    raise ValueError("%s needs a mesh row to name" % wanted)
                # The last entry: a mesh row's error is 0.0, so this also puts the
                # span's errors out of order, which is what makes the pair with
                # mesh_index_names_voxel_row informative rather than decorative.
                self.index_words = [(span[-1], mesh_rows[0])]
        elif wanted == "child0_out_of_range":
            branch = self._branch_nodes(builder)
            node = int(self._first_node(builder, "node_fields", branch))
            if not self.node_fields:
                self.node_fields = [(node, "child0", len(builder.nodes) + 9)]
        elif wanted == "child_not_next_in_preorder":
            branch = [
                i for i in self._branch_nodes(builder)
                if int(builder.nodes[i]["child0"]) == i + 1 and i + 2 < len(builder.nodes)
            ]
            if not branch:
                raise ValueError("%s needs a tree with a node after the first child" % wanted)
            node = int(self._first_node(builder, "node_fields", branch))
            if not self.node_fields:
                # A child that exists, in a place the builder never writes it: the bound
                # gate passes and the continuity gate is the only one that can answer.
                self.node_fields = [(node, "child0", int(builder.nodes[node]["child0"]) + 1)]
        elif wanted == "child1_before_child0":
            pair = self._two_child_nodes(builder)
            node = int(self._first_node(builder, "node_fields", pair))
            if not self.node_fields:
                self.node_fields = [(node, "child1", int(builder.nodes[node]["child0"]))]
        elif wanted == "half_named_children":
            pair = self._two_child_nodes(builder)
            node = int(self._first_node(builder, "node_fields", pair))
            if not self.node_fields:
                self.node_fields = [(node, "child0", int(K_INVALID_INDEX))]
        elif wanted == "vci_array_empty_but_claimed":
            if not self.node_fields:
                claimed = self._first_node(builder, "node_fields", range(len(builder.nodes)))
                self.node_fields = [(int(claimed), "voxel_index_count", 1)]
            if _index_array_length(builder) and not self.index_words:
                raise ValueError(
                    "vci_array_empty_but_claimed needs a tree with no voxel levels at "
                    "all, so pass a builder whose nodes name none"
                )
        return self

    @staticmethod
    def _branch_nodes(builder):
        """Nodes that name a first child, which is the only kind a child fault can move."""
        return [
            index for index, node in enumerate(builder.nodes)
            if int(node["child0"]) != int(K_INVALID_INDEX)
        ]

    @staticmethod
    def _two_child_nodes(builder):
        """Nodes that name both children: the only rows the child order laws can break."""
        return [
            index for index, node in enumerate(builder.nodes)
            if int(node["child0"]) != int(K_INVALID_INDEX)
            and int(node["child1"]) != int(K_INVALID_INDEX)
        ]

    def resolve_records(self, arrays: Dict[str, object]) -> "Faults":
        """Fill in the target of a record fault from the tables that were packed.

        Returns self, edited, and fills nothing an explicit list already names: a caller
        that passes ``rep_fields=[(7, "type", 3)]`` is asserting on row 7, and resolution
        would only move the assertion.

        The targets are read off the packed rows rather than off the tree because in v5 a
        row's kind, its ranges and its bricks are only facts once the attribute stream and
        the brick array have been laid out: which row is the second voxel row of a part, and
        which range is the last run of a mesh, decide whether the edit breaks the law a
        caller means.
        """
        if self.kind not in self.RECORD_KINDS:
            return self
        rows = arrays["representations"]
        ranges = arrays["material_ranges"]
        bricks = arrays["bricks"]
        total = len(rows)
        if not total:
            raise ValueError("%s needs at least one representation row" % self.kind)
        mesh_rows = [int(i) for i in range(total) if int(rows[i]["type"]) == REPRESENTATION_TYPE_MESH]
        voxel_rows = [int(i) for i in range(total) if int(rows[i]["type"]) == REPRESENTATION_TYPE_VOXEL]
        brick_rows = [i for i in voxel_rows if int(rows[i]["num_bricks"]) > 0]
        range_rows = [i for i in range(total) if int(rows[i]["num_material_ranges"]) > 0]
        wanted = self.kind
        if wanted == "representation_type_unknown":
            if not self.rep_fields:
                self.rep_fields = [(voxel_rows[0] if voxel_rows else mesh_rows[0], "type", 7)]
        elif wanted == "voxel_row_names_mesh_lanes":
            if not self.rep_fields:
                if not voxel_rows:
                    raise ValueError("%s needs a voxel row" % wanted)
                self.rep_fields = [(voxel_rows[0], "num_tris", 1)]
        elif wanted in ("attribute_stride_narrower_than_header", "attribute_stride_wider_than_header"):
            if not self.rep_fields:
                if not mesh_rows:
                    raise ValueError("%s needs a mesh row, whose attribute block the stride moves" % wanted)
                row = mesh_rows[0]
                honest = int(rows[row]["attribute_stride"])
                step = -2 if wanted.startswith("attribute_stride_narrower") else 4
                self.rep_fields = [(row, "attribute_stride", honest + step)]
        elif wanted == "decode_info_index_past_table":
            if not self.rep_fields:
                self.rep_fields = [(0, "decode_info_index", len(arrays["decode_infos"]) + 3)]
        elif wanted == "decode_info_index_not_row":
            if not self.rep_fields:
                info_total = len(arrays["decode_infos"])
                own = [i for i in range(total) if int(rows[i]["decode_info_index"]) == int(i)]
                if info_total < 2 or not own:
                    raise ValueError(
                        "%s needs two decode info rows and a table that addresses them by row" % wanted
                    )
                row = own[0]
                self.rep_fields = [(row, "decode_info_index", (row + 1) % info_total)]
        elif wanted == "material_index_past_names":
            if not self.range_fields:
                if not len(ranges):
                    raise ValueError("%s needs a material range to name a missing material with" % wanted)
                named = max(int(ranges[i]["material_index"]) for i in range(len(ranges)))
                row = mesh_rows[0] if mesh_rows else (range_rows[0] if range_rows else 0)
                self.range_fields = [
                    (int(rows[row]["first_material_range"]), "material_index", named + 5)
                ]
        elif wanted == "material_range_does_not_tile":
            if not self.range_fields:
                if not len(ranges):
                    raise ValueError("%s needs a material range to over-run the elements with" % wanted)
                row = max(range_rows or [0], key=lambda i: int(rows[i]["num_material_ranges"]))
                last = int(rows[row]["first_material_range"]) + int(rows[row]["num_material_ranges"]) - 1
                self.range_fields = [(last, "num_elements", int(ranges[last]["num_elements"]) + 1)]
        elif wanted == "material_range_first_element_not_zero":
            if not self.range_fields:
                if not len(ranges):
                    raise ValueError("%s needs a material range to move off zero" % wanted)
                row = range_rows[0] if range_rows else 0
                self.range_fields = [(int(rows[row]["first_material_range"]), "first_element", 1)]
        elif wanted == "mesh_row_range_past_array":
            if not self.rep_fields:
                index_total = len(arrays["mesh_indices"])
                if not mesh_rows:
                    raise ValueError("%s needs a mesh row" % wanted)
                row = max(mesh_rows, key=lambda i: int(rows[i]["num_tris"]))
                # Past the end of the index array by two triangles, which leaves the row's
                # own triangle count the only wrong number in the record.
                self.rep_fields = [
                    (row, "num_tris", (index_total - int(rows[row]["index_offset"])) // 3 + 2)
                ]
        elif wanted == "brick_row_range_past_array":
            if not self.rep_fields:
                if not brick_rows:
                    raise ValueError("%s needs a voxel row with bricks" % wanted)
                self.rep_fields = [(brick_rows[0], "brick_offset", len(bricks) + 1)]
        elif wanted == "brick_vertex_offset_absolute":
            if not self.brick_word_edits:
                target = self._retired_offset_target(rows, bricks, voxel_rows)
                self.brick_word_edits = [target]
        elif wanted == "first_brick_vertex_offset_nonzero":
            if not self.brick_word_edits:
                if not brick_rows:
                    raise ValueError("%s needs a voxel row with at least one brick" % wanted)
                row = brick_rows[0]
                first = int(rows[row]["brick_offset"])
                self.brick_word_edits = [
                    (first, Faults.VERTEX_OFFSET_WORD, int(rows[row]["num_voxels"]))
                ]
        elif wanted == "voxel_row_lod_error_zero":
            if not self.rep_fields:
                if not voxel_rows:
                    raise ValueError("%s needs a voxel row" % wanted)
                self.rep_fields = [(voxel_rows[0], "lod_error", 0.0)]
        return self

    @staticmethod
    def _retired_offset_target(rows, bricks, voxel_rows):
        """The first brick after one, in the row whose voxels do not start the stream.

        The retired container numbered this lane from the start of the whole voxel set, so
        a v5 file written the old way keeps the first brick at 0 and moves every later one
        by the number of voxels the earlier rows of the asset already hold. That is the
        spelling this kind writes: the row's own relative order stays intact, so the only
        law it breaks is the relative one.
        """
        prefix = 0
        for row in range(len(rows)):
            if int(rows[row]["type"]) != REPRESENTATION_TYPE_VOXEL:
                continue
            count = int(rows[row]["num_voxels"])
            bricks_in_row = int(rows[row]["num_bricks"])
            if count > 0 and bricks_in_row > 1 and prefix > 0:
                first = int(rows[row]["brick_offset"])
                for offset in range(1, bricks_in_row):
                    relative = int(bricks[first + offset]["vertex_offset"])
                    if relative:
                        return (first + offset, Faults.VERTEX_OFFSET_WORD, prefix + relative)
            prefix += count
        raise ValueError(
            "brick_vertex_offset_absolute needs a voxel row after another voxel row, so the "
            "retired global numbering differs from the relative one"
        )

    @staticmethod
    def _first_node(builder, already, candidates):
        """The first candidate node not already targeted by an explicit edit."""
        pinned = set(int(n) for n, _l, _v in getattr(builder.faults, already, ()) or ())
        for index in candidates:
            if int(index) not in pinned:
                return int(index)
        raise ValueError("no %s node is left for fault %r" % (already, builder.faults.kind))


# -----------------------------------------------------------------------------
# builder
# -----------------------------------------------------------------------------


#: Key of each payload slot inside a pack() result and the arrays object. These are
#: this module's own names and deliberately do NOT follow NAMING.md: the writer reads
#: the table by slot number, so renaming a published array word changes
#: ARRAY_NAMES only.
PACK_KEYS = (
    "material_blob",           # SLOT_MATERIAL_NAMES
    "instances",               # SLOT_INSTANCES
    "nodes",                   # SLOT_NODES
    "voxel_representation_indices",   # SLOT_VOXEL_REPRESENTATION_INDICES
    "representations",                # SLOT_REPRESENTATIONS
    "material_ranges",
    "decode_infos",
    "mesh_positions",
    "mesh_indices",
    "bricks",
    "attributes",
)

assert len(PACK_KEYS) == ARRAY_COUNT
assert len(set(PACK_KEYS)) == ARRAY_COUNT


def array_range(info: Dict[str, Tuple[int, int]], slot: int) -> Tuple[int, int]:
    """(payload offset, byte size) of one slot in a read_back result, by slot."""
    return info["ranges"][ARRAY_NAMES[int(slot)]]


def array_count(counts: Dict[str, int], slot: int) -> int:
    """Count of one payload slot in a counts dict, by slot."""
    return int(counts[ARRAY_NAMES[int(slot)]])


def payload_offsets(counts: Sequence[int]) -> Tuple[Tuple[int, int], ...]:
    """(payload offset, byte size) of each slot, indexed by slot number.

    The payload is the concatenation of the eleven arrays in table order, so these
    are the only coordinates a byte level assertion needs.
    """
    out: List[Tuple[int, int]] = []
    cursor = 0
    for slot in range(ARRAY_COUNT):
        size = int(counts[slot]) * int(ELEMENT_SIZES[slot])
        out.append((cursor, size))
        cursor += size
    return tuple(out)


#: Byte offset of each PackedNode lane inside its record, for byte evidence.
NODE_FIELD_BYTES = {name: int(NODE_DTYPE.fields[name][1]) for name in NODE_DTYPE.names}
assert max(NODE_FIELD_BYTES.values()) + 4 == NODE_DTYPE.itemsize

#: The same for a representation record: the lane a mesh row and a voxel row share, and
#: the offset the ladder gate quotes when it refuses a step (docs/CONTRACT.md 10.82).
REPRESENTATION_BYTES = {name: int(REPRESENTATION_DTYPE.fields[name][1]) for name in REPRESENTATION_DTYPE.names}
assert REPRESENTATION_BYTES["lod_error"] == 4
assert max(REPRESENTATION_BYTES.values()) + 4 == REPRESENTATION_DTYPE.itemsize


#: The absent marker as a Python int, for callers that build their own rows. The numpy
#: scalar above is what the writer stores; a table assembled by hand wants the int.
INVALID = int(K_INVALID_INDEX)


def node_record(**lanes):
    # type: (**object) -> np.ndarray
    """One PackedNode as a zero length 76 byte record, with the lanes the caller named.

    Published so a test that wants to assemble a node table itself does not have to
    repeat the lane names or the absent marker: every key is checked against NODE_DTYPE,
    so a retired spelling fails here rather than becoming a silent zero. Defaults are the
    format's own: a leaf (child0 absent), no instance, no mesh, an empty span.
    """
    unknown = [k for k in lanes if k not in NODE_FIELD_BYTES]
    if unknown:
        raise ValueError(
            "unknown node lane(s) %s; a v5 node record has %s" % (sorted(unknown), sorted(NODE_FIELD_BYTES))
        )
    row = np.zeros(1, dtype=NODE_DTYPE)
    row["child0"] = np.uint32(INVALID)
    row["child1"] = np.uint32(INVALID)
    row["instance_index"] = np.uint32(INVALID)
    row[NODE_MESH_FIELD] = np.uint32(INVALID)
    for lane, value in lanes.items():
        if lane in ("bounds_min", "bounds_max"):
            row[lane][0] = np.asarray(value, dtype=np.float32).reshape(3)
        elif lane == "lod_sphere":
            row[lane][0] = np.asarray(value, dtype=np.float32).reshape(4)
        elif lane in ("lod_error", "parent_lod_error"):
            row[lane] = np.float32(value)
        elif lane in ("mip_level", "child0", "child1", "instance_index", NODE_MESH_FIELD,
                      "voxel_index_offset", "voxel_index_count"):
            row[lane] = np.uint32(int(value) & 0xFFFFFFFF)
        else:
            raise ValueError("node lane %r is not writable through node_record" % (lane,))
    return row


def attribute_stride_for(has_tangents=False, num_tex_coords=1):
    # type: (bool, int) -> int
    """``getAttributeStride`` for one form choice, without a builder in hand (h 221-224).

    A hand assembled representation row needs a stride that agrees with the asset's
    attribute stream; the stream itself only exists once the writer runs, so the row
    helpers take the form switches and derive the width here.
    """
    if not 0 <= int(num_tex_coords) <= MAX_UVS:
        raise ValueError("num_tex_coords %r is outside the 0..%d the format stores" % (num_tex_coords, MAX_UVS))
    return NORMAL_BYTES + (TANGENT_BYTES if has_tangents else 0) + COLOR_BYTES + int(num_tex_coords) * UV_BYTES


def representation_record(voxel=False, lod_error=0.0, **lanes):
    # type: (bool, float, **object) -> np.ndarray
    """One PackedRepresentation as a zero length 56 byte record, with the lanes the caller named.

    Published so a test that wants to assemble a representation table itself does not have
    to repeat the lane names: every key is checked against REPRESENTATION_DTYPE, so a
    retired spelling fails here rather than becoming a silent zero. ``voxel=True`` writes
    the ``type`` lane (h 82-84), which is the only thing that distinguishes a mesh row from
    a voxel row: both kinds share the record, so a caller that fills the wrong pair gets a
    row that reads and draws as the other kind.
    """
    unknown = [k for k in lanes if k not in REPRESENTATION_BYTES]
    if unknown:
        raise ValueError(
            "unknown representation lane(s) %s; a v5 row has %s"
            % (sorted(unknown), sorted(REPRESENTATION_BYTES))
        )
    row = np.zeros(1, dtype=REPRESENTATION_DTYPE)
    row["type"] = np.uint32(REPRESENTATION_TYPE_VOXEL if voxel else REPRESENTATION_TYPE_MESH)
    row["lod_error"] = np.float32(lod_error)
    for lane, value in lanes.items():
        if lane == "lod_error":
            row["lod_error"] = np.float32(value)
        else:
            row[lane] = np.uint32(int(value) & 0xFFFFFFFF)
    return row


def voxel_row(lod_error, num_voxels=1, num_bricks=1, brick_offset=0, decode_info_index=0,
              first_material_range=0, num_material_ranges=1, attribute_offset=0,
              attribute_stride=None, has_tangents=False, num_tex_coords=1):
    # type: (float, int, int, int, int, int, int, int, object, bool, int) -> np.ndarray
    """A representation row that reads as a voxel level, with the lanes a decoder needs.

    The defaults are a row the reader can walk (one brick, one material range, a decode
    info row of its own) without any payload behind them, which is what a table level
    test wants; a caller that decodes geometry passes offsets into arrays it built.
    ``attribute_offset`` is a byte offset into the single attribute array and
    ``attribute_stride`` is that stream's record width, defaulting to the stride of the
    named form so a row and its stream cannot disagree by accident.
    """
    if lod_error <= 0.0:
        raise ValueError("a voxel row needs lod_error > 0, got %r" % (lod_error,))
    return representation_record(
        voxel=True,
        lod_error=lod_error,
        num_voxels=num_voxels,
        num_bricks=num_bricks,
        brick_offset=brick_offset,
        decode_info_index=decode_info_index,
        first_material_range=first_material_range,
        num_material_ranges=num_material_ranges,
        attribute_offset=attribute_offset,
        attribute_stride=(
            attribute_stride_for(has_tangents, num_tex_coords)
            if attribute_stride is None
            else int(attribute_stride)
        ),
    )


def mesh_row(num_verts=3, num_tris=1, position_offset=0, index_offset=0, attribute_offset=0,
             attribute_stride=None, has_tangents=False, num_tex_coords=1, decode_info_index=0,
             first_material_range=0, num_material_ranges=1, lod_error=0.0):
    # type: (int, int, int, int, int, object, bool, int, int, int, int, float) -> np.ndarray
    """A representation row that reads as a mesh: ``type`` 0, triangle lanes set.

    ``lod_error`` defaults to 0, which is what the mesh lane of a leaf carries; a coarse
    mesh level that the ladder gate is supposed to walk sets it like any other row.
    """
    return representation_record(
        voxel=False,
        lod_error=lod_error,
        num_verts=num_verts,
        num_tris=num_tris,
        position_offset=position_offset,
        index_offset=index_offset,
        attribute_offset=attribute_offset,
        attribute_stride=(
            attribute_stride_for(has_tangents, num_tex_coords)
            if attribute_stride is None
            else int(attribute_stride)
        ),
        decode_info_index=decode_info_index,
        first_material_range=first_material_range,
        num_material_ranges=num_material_ranges,
    )


def decode_info_row(num_sets=0, base=0):
    # type: (int, int) -> np.ndarray
    """One PackedDecodeInfo: four uv bias/scale slots, filled from ``base`` onwards."""
    row = np.zeros(1, dtype=DECODE_INFO_DTYPE)
    for index in range(min(int(num_sets), MAX_UVS)):
        row["uv_bias"][0][index][0] = np.float32(-1.0 - 0.25 * index)
        row["uv_bias"][0][index][1] = np.float32(-2.0 - 0.25 * index)
        row["uv_scale"][0][index][0] = np.float32(2.0 + 0.5 * index)
        row["uv_scale"][0][index][1] = np.float32(3.0 + 0.5 * index)
    return row


#: The caller facing names of the two tables a reader walks. A representation is one row
#: or the other, which is why the union is the row vocabulary: ``voxel`` is every lane
#: except the triangle lanes, ``mesh`` is every lane except the brick lanes, and
#: ``shared`` is what both rows carry. The row says which of the two it is in the
#: ``type`` lane (h 84) and nothing else, so the two halves never overlap.
REPRESENTATION_NAMES = {
    "shared": [
        "type", "lod_error", "decode_info_index", "first_material_range",
        "num_material_ranges", "attribute_offset", "attribute_stride",
    ],
    "voxel": ["num_voxels", "brick_offset", "num_bricks"],
    "mesh": ["num_verts", "position_offset", "num_tris", "index_offset"],
}
#: Lanes that carry geometry rather than a number: a table written without the payload
#: arrays can set them, but a payload offset is only honest inside a container. Both
#: offsets are into the shared arrays; ``attribute_offset`` is a byte offset into the
#: one attribute stream and is shared for exactly that reason.
MESH_GEOMETRY_LANES = ("position_offset", "index_offset")
VOXEL_GEOMETRY_LANES = ("brick_offset",)
SHARED_GEOMETRY_LANES = ("attribute_offset",)

#: The node columns a ladder test states per node. Everything else in a node record is
#: geometry a table writer has no business inventing, and ``node_record`` fills it with
#: the zeros a reader would see in an unused lane.
NODE_TABLE_ROW_FIELDS = (
    "child0", "child1", "instance_index", NODE_MESH_FIELD,
    "voxel_index_offset", "voxel_index_count", "lod_error", "parent_lod_error", "mip_level",
)
REPRESENTATION_TABLE_ROW_FIELDS = ("lod_error", "num_voxels", "num_bricks", "num_verts", "num_tris")


def representation_rows(kind, count, base_error=1.0, factor=2.0, tie=None, **lanes):
    # type: (str, int, float, float, object, **object) -> List[np.ndarray]
    """``count`` representation rows of one kind, errors listed in the stored order.

    The order here is the order the table will hold, which is fine to coarse for an honest
    ladder. ``tie`` is a pair of positions inside the run that end up sharing one
    ``lod_error``: ``tie=(0, 1)`` ties the fine end, ``tie=(count-2, count-1)`` the coarse
    end. The later position takes the earlier value, so the run stays otherwise strictly
    increasing and the only ambiguity left in the table is which of the two rows an end of
    a ladder picks.

    A mesh run takes the same treatment: the builder states zero for a mesh row
    (AssemblyTreeResources.h 70-73), and setting the lane to a value is exactly the
    unruled shape a gate test needs, because the ladder gate reads the lane and nothing
    else.
    """
    if kind not in ("voxel", "mesh"):
        raise ValueError("representation kind must be voxel or mesh, got %r" % (kind,))
    count = int(count)
    if count < 0:
        raise ValueError("a representation run cannot be negative")
    for lane in lanes:
        if lane not in REPRESENTATION_BYTES:
            raise ValueError(
                "unknown representation lane %r, the writable v5 lanes are %s"
                % (lane, sorted(REPRESENTATION_BYTES))
            )
    errors = [float(base_error) * (float(factor) ** step) for step in range(count)]
    if tie is not None:
        pair = [int(v) for v in tie]
        if len(pair) != 2 or any(not 0 <= position < count for position in pair):
            raise ValueError("tie must be two positions inside a run of %d, got %s" % (count, tie))
        errors[max(pair)] = errors[min(pair)]
    rows = []
    for step in range(count):
        if kind == "voxel":
            rows.append(voxel_row(errors[step], **lanes))
        else:
            rows.append(mesh_row(**lanes))
            rows[-1]["lod_error"] = np.float32(errors[step])
    return rows


def write_representation_table(rows, path=None):
    # type: (Sequence[object], Optional[str]) -> str
    """Stack representation records into a REPRESENTATION_DTYPE array and save it.

    Rows may be records from ``voxel_row``/``mesh_row``/``representation_record`` or plain
    dicts of lanes. An empty list is legal and returns an empty table, because a tree whose
    spans name no row at all is one of the shapes a reader has to answer.
    """
    records = []
    for row in rows:
        if isinstance(row, dict):
            for lane in row:
                if lane not in REPRESENTATION_BYTES:
                    raise ValueError(
                        "unknown representation lane %r, the writable v5 lanes are %s"
                        % (lane, sorted(REPRESENTATION_BYTES))
                    )
            rest = {k: v for k, v in row.items() if k not in ("type", "lod_error")}
            records.append(
                representation_record(
                    voxel=int(row.get("type", REPRESENTATION_TYPE_MESH)) == REPRESENTATION_TYPE_VOXEL,
                    lod_error=float(row.get("lod_error", 0.0) or 0.0),
                    **rest
                )
            )
        else:
            records.append(np.asarray(row, dtype=REPRESENTATION_DTYPE))
    table = (
        np.concatenate(records).astype(REPRESENTATION_DTYPE)
        if records
        else np.zeros(0, dtype=REPRESENTATION_DTYPE)
    )
    return _write_np_table(table, "representations", path)


def read_representation_table(path, count=None):
    # type: (str, Optional[int]) -> List[Dict[str, object]]
    """Representation rows as dicts: kind from the type lane, values from the bytes.

    ``lod_error`` comes back as a Python float and every other lane as an int, so a test can
    compare a reader's answer to an expected row list without numpy in the assertion.
    """
    table = _read_np_table(path, REPRESENTATION_DTYPE)
    if count is not None and int(count) != len(table):
        raise ValueError("the file holds %d representations, the caller said %d" % (len(table), int(count)))
    return representation_facts(table)


def representation_facts(table):
    # type: (object) -> List[Dict[str, object]]
    """Every row of a representation table as the reader's own view of it."""
    out = []
    for row in table:
        item = {name: int(row[name]) for name in REPRESENTATION_DTYPE.names}
        item["lod_error"] = float(row["lod_error"])
        item["kind"] = "voxel" if int(row["type"]) == REPRESENTATION_TYPE_VOXEL else "mesh"
        out.append(item)
    return out


def _table_path(name, path=None):
    # type: (str, Optional[str]) -> str
    if path is not None:
        return path
    root = os.path.join(os.environ.get("TEMP") or ".", "atree_dev4_tables")
    if not os.path.isdir(root):
        os.makedirs(root)
    return os.path.join(root, name + ".npy")


def _write_np_table(table, name, path=None):
    # type: (np.ndarray, str, Optional[str]) -> str
    target = _table_path(name, path)
    np.save(target, table)
    return target.replace("\\", "/")


def _read_np_table(target, dtype):
    # type: (str, np.dtype) -> np.ndarray
    table = np.load(target if target.endswith(".npy") else target + ".npy")
    if table.dtype != np.dtype(dtype):
        raise ValueError("table dtype is %s, the published table is %s" % (table.dtype, np.dtype(dtype)))
    return table


def write_node_table(rows, path=None):
    # type: (Sequence[object], Optional[str]) -> str
    """Stack plain per node dicts into a real NODE_DTYPE array and save it.

    A caller states only ``NODE_TABLE_ROW_FIELDS``; the geometry lanes come from
    ``node_record``, which fills them with the zeros an unused lane holds in a real file. So
    a ladder table can be written without any mesh, brick or instance geometry behind it,
    and what ``read_node_table`` returns is still what a reader unpacks. A row may also be a
    record already: a record is not rewritten into the live lane name, because it is the
    bytes.
    """
    records = []
    for row in rows:
        if isinstance(row, dict):
            unknown = set(row) - set(NODE_TABLE_ROW_FIELDS)
            if unknown:
                raise ValueError(
                    "node table rows state %s, got %s" % (list(NODE_TABLE_ROW_FIELDS), sorted(unknown))
                )
            child0 = int(row.get("child0", K_INVALID_INDEX))
            child1 = int(row.get("child1", K_INVALID_INDEX))
            leaf = child0 == int(K_INVALID_INDEX)
            records.append(
                node_record(
                    instance_index=row.get("instance_index", K_INVALID_INDEX),
                    mesh_representation_index=row.get(NODE_MESH_FIELD, K_INVALID_INDEX),
                    voxel_index_offset=int(row.get("voxel_index_offset", 0) or 0),
                    voxel_index_count=int(row.get("voxel_index_count", 0) or 0),
                    lod_error=float(row.get("lod_error", 0.0) or 0.0),
                    parent_lod_error=float(row.get("parent_lod_error", 0.0) or 0.0),
                    mip_level=int(row.get("mip_level", 0) or 0),
                    child0=K_INVALID_INDEX if leaf else child0,
                    child1=K_INVALID_INDEX if leaf else child1,
                )
            )
        else:
            records.append(np.asarray(row, dtype=NODE_DTYPE))
    table = np.concatenate(records).astype(NODE_DTYPE) if records else np.zeros(0, dtype=NODE_DTYPE)
    return _write_np_table(table, "nodes", path)


def read_node_table(path, span_index=None, count=None):
    # type: (str, Optional[Sequence[int]], Optional[int]) -> List[Dict[str, object]]
    """Node rows as plain dicts, with the span cut out of ``span_index`` when given.

    Returns one dict per row in ``NODE_TABLE_ROW_FIELDS`` plus ``leaf``. Pass
    ``span_index``, the voxel_representation_indices array read back from the same asset, and
    each row also carries ``voxel_representations``: the representation ids the span names,
    in stored order, and ``span_reaches`` when the span runs past that array. A test then has
    the span and the errors of the rows it names in one place, which is what a ladder
    assertion needs.
    """
    table = _read_np_table(path, NODE_DTYPE)
    if count is not None and int(count) != len(table):
        raise ValueError("the file holds %d nodes, the caller said %d" % (len(table), int(count)))
    words = None if span_index is None else [int(v) for v in np.asarray(span_index).reshape(-1)]
    out = []
    for row in table:
        item = {name: int(row[name]) for name in NODE_TABLE_ROW_FIELDS}
        item["lod_error"] = float(row["lod_error"])
        item["parent_lod_error"] = float(row["parent_lod_error"])
        item["leaf"] = item["child0"] == int(K_INVALID_INDEX)
        if words is not None:
            start = item["voxel_index_offset"]
            length = item["voxel_index_count"]
            item["voxel_representations"] = list(words[start:start + length])
            item["span_reaches"] = start + length > len(words)
        out.append(item)
    return out


def projection_node_table(manifest):
    # type: (Dict[str, object]) -> List[Dict[str, object]]
    """Node rows as plain dicts, in the layout the manifest describes.

    The fixture columns a ladder test states as values (children, instance, mesh row, span,
    the node's own error, parent error, mip level) are read out of ``arrays["nodes"]``, the
    stacked record array that went into the file, so what comes back is what a reader
    unpacks. The builder's intent (which representation ids the chain named, in which order
    it was requested, and the tie groups of the written order) comes from ``manifest["nodes"]``.

    This is the fixture's projection, not the product's: the projection a reader publishes is
    ``core.model.HierarchyIndex``, and a test compares the two.
    """
    rows = manifest["arrays"]["nodes"]
    out = []
    for node in manifest["nodes"]:
        index = int(node["index"])
        row = rows[index]
        out.append(
            {
                "index": index,
                "leaf": bool(node["leaf"]),
                "child0": int(row["child0"]),
                "child1": int(row["child1"]),
                "instance": int(row["instance_index"]),
                "mesh_representation": int(row[NODE_MESH_FIELD]),
                "voxel_index_offset": int(row["voxel_index_offset"]),
                "voxel_index_count": int(row["voxel_index_count"]),
                "lod_error": float(row["lod_error"]),
                "parent_lod_error": float(row["parent_lod_error"]),
                "mip_level": int(row["mip_level"]),
                # The order the bytes carry, and the order the caller asked for. They differ
                # exactly when the writer sorted, which is what an order test pins.
                "voxel_representations": [int(v) for v in node["voxel_representations"]],
                "requested_order": [int(v) for v in node["voxel_representations_requested"]],
                "lod_errors": [None if v is None else float(v) for v in node["lod_errors"]],
                "tie_groups": list(node["tie_groups"]),
            }
        )
    return out


def projection_representation_table(manifest):
    # type: (Dict[str, object]) -> List[Dict[str, object]]
    """Representation rows as plain dicts, mesh and voxel rows in stored array order.

    Every lane comes from ``arrays["representations"]``, so a mesh row and a voxel row of the
    same table are both present and both are described the way the container describes them:
    ``kind`` is read from the type lane, because that u32 is the only thing in v5 that says
    which of the two a row is. ``users`` is derived from the node table the same way a reader derives
    it, from the nodes that name the row, so it is an answer rather than a claim.
    """
    rows = manifest["arrays"]["representations"]
    users: Dict[int, List[int]] = {}
    for node in manifest["nodes"]:
        index = int(node["index"])
        mesh = node.get(NODE_MESH_FIELD, None)
        if mesh is not None and int(mesh) != int(K_INVALID_INDEX):
            users.setdefault(int(mesh), []).append(index)
        for entry in node["voxel_representations"]:
            users.setdefault(int(entry), []).append(index)
    spaces = manifest["representation_space"]
    out = []
    for index in range(len(rows)):
        row = rows[index]
        item = {name: int(row[name]) for name in REPRESENTATION_DTYPE.names}
        item["representation_index"] = index
        item["lod_error"] = float(row["lod_error"])
        item["kind"] = "voxel" if int(row["type"]) == REPRESENTATION_TYPE_VOXEL else "mesh"
        item["space"] = spaces[index] if index < len(spaces) else None
        item["users"] = users.get(index, [])
        out.append(item)
    return out


def manifest_ladder_facts(manifest):
    # type: (Dict[str, object]) -> Dict[str, object]
    """Per node: the span as stored, the reply list, and what each end of ladder rule answers.

    A thin view over ``manifest["faults"]["chain_facts"]``, which the writer computed from the
    arrays that went into the file. It adds nothing the bytes do not say; it puts the two
    rival answers side by side so a test compares one assertion instead of reconstructing the
    ranking: ``by_value`` is the ruling (smallest ``lod_error`` is finest, and the smallest
    stored position of an equal run wins it), ``by_position`` is what "first row" and "last
    row" answer, and on a span whose mesh row was appended they are different rows.
    """
    facts = []
    for record in manifest["faults"]["chain_facts"]:
        entries = record["written"]
        mesh = record["mesh_row"]
        reply = list(entries) + ([mesh] if mesh is not None else [])
        facts.append(
            {
                "node": record["node"],
                "leaf": record["leaf"],
                "span": list(record["span"]),
                "span_reaches": record["span_reaches"],
                "written": list(entries),
                "kinds": list(record["kinds"]),
                "lod_errors": [None if v is None else float(v) for v in record["lod_errors"]],
                "mesh_row": mesh,
                "mesh_row_is_mesh": record["mesh_row_is_mesh"],
                "missing_entries": list(record["missing_entries"]),
                "reply_list": reply,
                "reply_list_errors": [
                    None if v is None else float(v) for v in record["reply_list_errors"]
                ],
                "reply_list_monotonic": record["reply_list_monotonic"],
                "reply_list_descends_at": [list(v) for v in record["reply_list_descends_at"]],
                "monotonic": record["monotonic"],
                "descending_pairs": [list(v) for v in record["descending_pairs"]],
                "tie_groups": list(record["tie_groups"]),
                "by_value": [record["finest_voxel_by_value"], record["coarsest_voxel_by_value"]],
                "by_position": [record["finest_by_position"], record["coarsest_by_position"]],
                "last_reply_row": reply[-1] if reply else None,
                "ends_agree": record["ends_agree"],
            }
        )
    report = manifest["faults"]["order_report"]
    return {
        "nodes": facts,
        "report": dict(report),
        "spans_with_ties": [f["node"] for f in facts if f["tie_groups"]],
        "reply_lists_that_fall": report["nodes_with_descending_reply_list"],
        "spans_that_fall": report["nodes_with_descending_span"],
    }


def write_projection_tables(manifest=None, node_rows=None, representation_rows=None,
                            span_index=None, out_dir=None):
    # type: (Optional[Dict[str, object]], Optional[Sequence[object]], Optional[Sequence[object]], Optional[Sequence[int]], Optional[str]) -> Dict[str, object]
    """Write the two projection tables a ladder test states, and index them.

    Give it a ``manifest`` from any writer and it derives both tables from the arrays that
    went into the file, which is the shortest way to ask "does the shape I just built
    survive the projection". Or pass the rows yourself, which is how a test writes a ladder
    table that no honest builder produces; a caller may also mix, so a manifest derived
    representation table can be paired with node rows it invents.

    ``span_index`` is the voxel_representation_indices array; pass it and each node row gains
    ``voxel_representations``, so the returned ``nodes`` answer the span question without a
    second read. Returns the paths, the rows, and the same rows re-read from disk, because a
    projection helper that cannot show its bytes round tripped is only an intention.
    """
    if manifest is None and node_rows is None and representation_rows is None:
        raise ValueError("pass a manifest, or node rows, or representation rows")
    if out_dir is None:
        out_dir = os.path.join(os.environ.get("TEMP") or ".", "atree_dev4_tables")
    if not os.path.isdir(out_dir):
        os.makedirs(out_dir)
    node_target = os.path.join(out_dir, "nodes.npy")
    representation_target = os.path.join(out_dir, "representations.npy")

    nodes = projection_node_table(manifest) if manifest is not None else None
    representations = (
        projection_representation_table(manifest) if manifest is not None else None
    )
    if node_rows is not None:
        nodes = [dict(row) for row in node_rows]
    if representation_rows is not None:
        representations = list(representation_rows)

    # A caller that hand writes node rows states only the columns of the ladder question,
    # so the geometry lanes have to be filled before the file can claim to be a PackedNode
    # array. Rows derived from a manifest already carry them and are left alone.
    saved_nodes = write_node_table(
        node_rows if node_rows is not None else (manifest["arrays"]["nodes"] if manifest else []),
        node_target,
    )
    if representation_rows is not None:
        saved_representations = write_representation_table(representation_rows, representation_target)
    else:
        saved_representations = write_representation_table(
            manifest["arrays"]["representations"] if manifest else [], representation_target
        )
    counts = None if manifest is None else {k: int(v) for k, v in manifest["counts"].items()}
    return {
        "node_table": saved_nodes.replace("\\", "/"),
        "representation_table": saved_representations.replace("\\", "/"),
        "nodes": nodes,
        "representations": representations,
        "counts": counts,
        "span_index": None if span_index is None else [int(v) for v in np.asarray(span_index).reshape(-1)],
        "read_nodes": read_node_table(saved_nodes, span_index=span_index),
        "read_representations": read_representation_table(saved_representations),
    }


def read_projection_tables(paths):
    # type: (Dict[str, str]) -> Dict[str, object]
    """Re-read what ``write_projection_tables`` wrote, from the file names it returned.

    Accepts either the mapping it publishes or the two paths as a tuple, so a test that kept
    only the names still gets the rows.
    """
    if isinstance(paths, (tuple, list)):
        node_path, representation_path = paths[0], paths[1]
    else:
        node_path = paths["node_table"]
        representation_path = paths["representation_table"]
    return {
        "nodes": read_node_table(node_path),
        "representations": read_representation_table(representation_path),
    }


class AtreeBuilder(object):
    """Accumulates the eleven payload arrays and writes a valid container."""

    def __init__(
        self,
        num_tex_coords: int = 1,
        has_tangents: bool = False,
        has_vertex_colors: bool = False,
        voxel_ndf: int = 1,
        normal_precision: int = -1,
        num_rays: int = 64,
        ray_backup: float = 0.0,
        separable: int = 0,
        voxel_opacity: int = 0,
        mesh_row_error: object = None,
        faults: Optional[Faults] = None,
    ) -> None:
        if not (0 <= num_tex_coords <= MAX_UVS):
            raise ValueError("num_tex_coords must be in 0..4")
        self.faults = faults if faults is not None else Faults()
        self.num_tex_coords = int(num_tex_coords)
        self.has_tangents = bool(has_tangents)
        self.has_vertex_colors = bool(has_vertex_colors)
        self.voxel_ndf = int(voxel_ndf)
        self.normal_precision = int(normal_precision)
        # Build settings the header records. These defaults are the form the four
        # shipped v5 bakes carry, read from their headers on 2026-12-13: one UV set, no
        # tangents, no vertex colours, ndf on, opacity off, separable off, precision -1.
        # ``attribute_stride`` is 12 here, which is the stride of all four files.
        self.num_rays = int(num_rays)
        self.ray_backup = float(ray_backup)
        self.separable = int(separable)
        self.voxel_opacity = int(voxel_opacity)

        self.material_names: List[str] = []
        self.instances: List[Dict[str, object]] = []
        # Groups of representations that came from one source mesh, keyed by the
        # mesh representation index. The name follows dev2's NAMING.md later; the
        # container stores none of it.
        self.groups: List[Dict[str, object]] = []
        self.nodes: List[Dict[str, object]] = []
        self.mesh_specs: List[Optional[MeshSpec]] = []
        self.voxel_specs: List[Optional[VoxelSpec]] = []
        self.representation_space: List[str] = []
        # node index -> the chain as pack() wrote it, filled by pack().
        self.written_chains: Dict[int, List[int]] = {}
        # node index -> chain_evidence() of the written chain, filled by pack().
        self.chain_records: Dict[int, Dict[str, object]] = {}
        self._next_node_index = 0
        # None keeps every mesh row at the 0.0 the format states. A float sets all of
        # them; a dict maps representation index to value. Only an unruled shape needs
        # this, so the default is the format's own answer.
        self.mesh_row_error = mesh_row_error

    def _mesh_row_error(self, representation_index):
        # type: (int) -> float
        if self.mesh_row_error is None:
            return 0.0
        if isinstance(self.mesh_row_error, dict):
            return float(self.mesh_row_error.get(int(representation_index), 0.0))
        return float(self.mesh_row_error)

    # -- table growth ---------------------------------------------------------

    def add_material(self, name: str) -> int:
        if any(ord(ch) > 127 for ch in name):
            raise ValueError("material names must be ASCII")
        if "\0" in name:
            raise ValueError("material names must not contain NUL")
        self.material_names.append(name)
        return len(self.material_names) - 1

    def add_mesh_representation(self, spec: MeshSpec, space: str = SPACE_LOCAL) -> int:
        _check_space_token(space, "mesh")
        self.mesh_specs.append(spec)
        self.voxel_specs.append(None)
        self.representation_space.append(space)
        return len(self.mesh_specs) - 1

    def add_voxel_representation(self, spec: VoxelSpec, space: str = SPACE_LOCAL) -> int:
        _check_space_token(space, "voxel")
        self.mesh_specs.append(None)
        self.voxel_specs.append(spec)
        self.representation_space.append(space)
        return len(self.mesh_specs) - 1

    def add_group(self, mesh_representation: int, voxel_representations: Sequence[int]) -> int:
        """Record that a mesh representation and these voxel levels came from one source mesh.

        Nothing is written for it: v5 has no source-mesh table, and an instance no
        longer names one. The group is bookkeeping for the fixture and the
        manifest, and it is checked instead of trusted, because the only place
        the format states this belonging is the leaf nodes themselves.
        """
        mesh = int(mesh_representation)
        levels = [int(v) for v in voxel_representations]
        if not 0 <= mesh < len(self.mesh_specs) or self.mesh_specs[mesh] is None:
            raise ValueError("group does not name a mesh representation: %d" % mesh)
        for level in levels:
            if not 0 <= level < len(self.voxel_specs) or self.voxel_specs[level] is None:
                raise ValueError("group does not name a voxel representation: %d" % level)
            if self.representation_space[level] != SPACE_LOCAL:
                raise ValueError("a local group holds local space levels only, %d is %s" % (level, self.representation_space[level]))
        self.groups.append({"mesh_representation": mesh, "voxel_representations": levels})
        return len(self.groups) - 1

    def add_instance(self, transform: Sequence[Sequence[float]]) -> int:
        """One placement of the source mesh: matrix rows plus the largest axis scale."""
        if isinstance(transform, (int, np.integer)):
            raise ValueError(
                "a v5 instance holds only a transform; the v3 source index argument is gone "
                "and ownership comes from the leaf nodes, so call add_instance(matrix)"
            )
        matrix = np.asarray(transform, dtype=np.float32).reshape(3, 4)
        scales = np.sqrt(np.sum(np.asarray(matrix[:, :3], dtype=np.float64) ** 2, axis=0))
        self.instances.append({"transform": matrix, "max_scale": float(scales.max())})
        return len(self.instances) - 1

    def add_node(self, **kwargs) -> int:
        node = {
            "bounds_min": np.zeros(3, dtype=np.float32),
            "bounds_max": np.zeros(3, dtype=np.float32),
            "lod_sphere": np.array([0.0, 0.0, 0.0, 0.0], dtype=np.float32),
            "lod_error": np.float32(0.0),
            "parent_lod_error": np.float32(0.0),
            "mip_level": np.uint32(0),
            "child0": K_INVALID_INDEX,
            "child1": K_INVALID_INDEX,
            "instance_index": K_INVALID_INDEX,
            NODE_MESH_FIELD: K_INVALID_INDEX,
            "voxel_representations": [],
        }
        # One accepted spelling (NAMING.md A122 has landed). A caller that still names
        # the retired lane lands an unknown node key, which the record build refuses
        # rather than silently rewriting into the live one.
        unknown = set(kwargs) - set(node)
        if unknown:
            raise ValueError(
                "unknown node field(s) %s, a v5 node row has %s"
                % (sorted(unknown), sorted(node))
            )
        node.update(kwargs)
        index = len(self.nodes)
        node["index"] = index
        self.nodes.append(node)
        return index

    # -- derived geometry -----------------------------------------------------

    def nodes_of_instance(self, instance: int) -> List[int]:
        """Leaf nodes naming this instance, which is how v5 says what it places."""
        return [
            int(n["index"]) for n in self.nodes if int(n["instance_index"]) == int(instance)
        ]

    def representations_of_instance(self, instance: int) -> Dict[str, object]:
        """What a placement draws, read back the way a reader has to.

        v3 asked the instance which source mesh it came from. v5 has no such field, so the
        answer comes from the leaf nodes: their mesh representation index and the
        voxel chain they name.
        """
        users = self.nodes_of_instance(instance)
        meshes: List[int] = []
        levels: List[int] = []
        for index in users:
            node = self.nodes[index]
            mesh = int(node[NODE_MESH_FIELD])
            if mesh != int(K_INVALID_INDEX) and mesh not in meshes:
                meshes.append(mesh)
            for level in [int(c) for c in node["voxel_representations"]]:
                if level not in levels:
                    levels.append(level)
        return {"nodes": users, "mesh_representations": meshes, "voxel_representations": levels}

    def chain_of_node(self, node_index: int) -> List[int]:
        """The node's voxel representations in the order v5 stores them: fine to coarse.

        ``pack`` writes exactly this list at the node's voxel_index_offset, so a
        test that wants the on disk order asks for it here instead of assuming the
        order it passed to add_node.
        """
        return order_voxel_chain(
            self.nodes[int(node_index)]["voxel_representations"], self.voxel_specs
        )

    def world_positions(self, representation_index: int) -> np.ndarray:
        """Representation points expressed in assembly space."""
        mesh = self.mesh_specs[representation_index]
        if mesh is not None:
            users = [n for n in self.nodes if int(n[NODE_MESH_FIELD]) == int(representation_index)]
            points = []
            for node in users:
                inst = self.instances[int(node["instance_index"])]
                points.append(transform_points(inst["transform"], mesh.positions))
            if not points:
                points = [mesh.positions.copy()]
            return np.concatenate(points, axis=0)
        spec = self.voxel_specs[representation_index]
        centers = voxel_centers(spec)
        if self.representation_space[representation_index] == SPACE_LOCAL:
            users = [n for n in self.nodes if representation_index in [int(c) for c in n["voxel_representations"]]]
            if users:
                inst = self.instances[int(users[0]["instance_index"])]
                return transform_points(inst["transform"], centers)
        return centers

    def chain_span(self, node_index: int) -> List[int]:
        """Positions in the voxel index array that this node's span occupies.

        ``pack`` appends every node's chain to one array in node order, so the span of
        a node is a run whose start is the total length of the earlier chains. The
        length is the same whatever an order knob does to the entries, which is why
        this is derivable before the file is written and why a reference fault can name
        the word it means to move.
        """
        index = int(node_index)
        if not 0 <= index < len(self.nodes):
            raise ValueError("no node %d in a %d node tree" % (index, len(self.nodes)))
        start = 0
        for earlier in range(index):
            start += len(order_voxel_chain(self.nodes[earlier]["voxel_representations"], self.voxel_specs))
        return [start + step for step in range(len(order_voxel_chain(self.nodes[index]["voxel_representations"], self.voxel_specs)))]

    # -- serialization --------------------------------------------------------

    def attribute_stride(self) -> int:
        """``getAttributeStride`` (AssemblyTreeResources.h 221-224), one formula for both kinds.

        Normal, tangent when the asset has them, colour always, then one UV set per
        ``num_tex_coords``. Mesh vertices and voxels share the stream, so there is one
        stride in the file and one here; ``has_vertex_colors`` does not enter it because a
        mesh without colours still stores white rather than dropping the lane.
        """
        return (
            NORMAL_BYTES
            + (TANGENT_BYTES if self.has_tangents else 0)
            + COLOR_BYTES
            + int(self.num_tex_coords) * UV_BYTES
        )

    def _chain_to_write(
        self, node_index: int, requested: Sequence[int], honest: Sequence[int]
    ) -> List[int]:
        """The chain pack() puts on disk for one node, after any chain knob.

        ``honest`` is order_voxel_chain's fine to coarse answer, computed for every
        node whether or not a knob is on. A chain of fewer than two entries has no
        order to get wrong, so a knob leaves it alone: a decreasing ladder needs two
        entries to decrease between. ``chain_nodes`` scopes the knob to named nodes,
        which is how one bad ladder sits in an otherwise legal asset.
        """
        nodes = self.faults.chain_nodes
        if nodes is not None and node_index not in nodes:
            return list(honest)
        mode = self.faults.chain_order
        if mode is None or mode == "fine_to_coarse" or len(honest) < 2:
            return list(honest)
        if mode == "as_listed":
            return list(requested)
        if mode == "reversed":
            return list(reversed(honest))
        raise ValueError("unhandled chain_order %r" % (mode,))

    def pack(self) -> Dict[str, np.ndarray]:
        arrays = _EmptyArrays()
        arrays.material_blob = pack_material_names(self.material_names)
        instance_rows = []
        for inst in self.instances:
            row = np.zeros(1, dtype=INSTANCE_DTYPE)
            row["transform"][0] = inst["transform"]
            row["max_scale"] = np.float32(inst["max_scale"])
            instance_rows.append(row)
        arrays.instances = _stack(instance_rows, INSTANCE_DTYPE)

        # Representations, decode infos, material ranges and the attribute stream are all
        # written in representation order: a row's attribute_offset is where the one stream
        # stood when the row was laid out, which is exactly what the builder does at
        # ``Encode/AssemblyTreeEncode.cpp`` 696 and 725, and the stream has no gaps because
        # nothing between two rows is ever written.
        representation_rows = []
        decode_rows = []
        material_range_rows = []
        mesh_positions = []
        mesh_indices = []
        attribute_blocks = []
        brick_rows = []
        expected: Dict[str, object] = {
            "bricks": [],
            "brick_rows": [],
            "brick_tables": [],
            "attributes": [],
            "uvs": [],
        }

        stride = self.attribute_stride()
        stream_bytes = 0
        stream_records = 0
        global_vert = 0
        global_index = 0
        global_brick = 0
        voxel_materials = 0

        for representation_index, (mesh, voxels) in enumerate(zip(self.mesh_specs, self.voxel_specs)):
            row = np.zeros(1, dtype=REPRESENTATION_DTYPE)
            decode = np.zeros(1, dtype=DECODE_INFO_DTYPE)
            bias, scale = _decode_info_for(representation_index, self.num_tex_coords)
            decode["uv_bias"][0] = bias
            decode["uv_scale"][0] = scale
            # v5 addresses the decode info table by row number (h 86, encode 665), so the
            # lane is the loop counter and nothing else.
            row["decode_info_index"] = np.uint32(representation_index)
            row["attribute_stride"] = np.uint32(stride)
            row["attribute_offset"] = np.uint32(stream_bytes)
            first_range = len(material_range_rows)
            if mesh is not None:
                ranges = _runs_from_elements(mesh.material_per_tri)
                for first, count, material in ranges:
                    rr = np.zeros(1, dtype=MATERIAL_RANGE_DTYPE)
                    rr["first_element"] = np.uint32(first)
                    rr["num_elements"] = np.uint32(count)
                    rr["material_index"] = np.uint32(material)
                    material_range_rows.append(rr)
                row["type"] = np.uint32(REPRESENTATION_TYPE_MESH)
                # 0.0 is what the format states for a mesh row (AssemblyTreeResources.h
                # 71-73: a mesh is exact, so it is the finest representation and its error
                # lane is zero). The override exists so a test can aim at the one gate that
                # reads this lane: a mesh row dropped into a voxel span is refused by the
                # ladder gate only because of this value, and with a value of its own the
                # same file walks through, which is how the unruled row is demonstrably
                # unruled.
                row["lod_error"] = np.float32(self._mesh_row_error(representation_index))
                row["num_verts"] = np.uint32(len(mesh.positions))
                row["position_offset"] = np.uint32(global_vert)
                row["num_tris"] = np.uint32(len(mesh.triangles))
                row["index_offset"] = np.uint32(global_index)
                positions = np.asarray(mesh.positions, dtype=np.float32).reshape(-1, 3)
                triangles = np.asarray(mesh.triangles, dtype=np.uint32).reshape(-1)
                mesh_positions.append(positions)
                # Indices are stored local to the representation, as the builder does.
                mesh_indices.append(triangles)
                block = self._encode_attribute_block(
                    len(positions), representation_index, stream_records, bias, scale, kind="mesh"
                )
                attribute_blocks.append(block)
                expected["attributes"].append(
                    {
                        "representation_index": representation_index,
                        "kind": "mesh",
                        "stride": stride,
                        "records": len(positions),
                        "first_record": stream_records,
                        "bytes": block[:1].tobytes(),
                        "last_bytes": block[-1:].tobytes(),
                        "offset": stream_bytes,
                    }
                )
                expected["uvs"].append(
                    {
                        "representation_index": representation_index,
                        "kind": "mesh",
                        "bias": bias.tolist(),
                        "scale": scale.tolist(),
                    }
                )
                stream_bytes += int(block.size)
                stream_records += len(positions)
                global_vert += len(positions)
                global_index += len(triangles)
            else:
                ranges = _runs_from_elements([b.material for b in voxels.bricks])
                for first, count, material in ranges:
                    rr = np.zeros(1, dtype=MATERIAL_RANGE_DTYPE)
                    rr["first_element"] = np.uint32(first)
                    rr["num_elements"] = np.uint32(count)
                    rr["material_index"] = np.uint32(material)
                    material_range_rows.append(rr)
                row["type"] = np.uint32(REPRESENTATION_TYPE_VOXEL)
                row["lod_error"] = np.float32(voxels.lod_error)
                masks = np.asarray([b.mask for b in voxels.bricks], dtype=np.uint64)
                positions = np.asarray([b.position for b in voxels.bricks], dtype=np.int64).reshape(-1, 3)
                maxes = np.asarray([b.block_max for b in voxels.bricks], dtype=np.int64).reshape(-1, 3)
                counts = popcount_bulk(masks)
                # Relative to this row's first voxel: the exclusive prefix of the brick
                # occupancies, so the first brick of every row says 0 (h 131-133). A row
                # with no bricks has no prefix to state, so the empty case is built rather
                # than left to the concatenate below, which would say one zero.
                if len(counts):
                    vertex_offsets = np.concatenate(
                        (np.zeros(1, dtype=np.int64), np.cumsum(counts)[:-1])
                    ).astype(np.uint32)
                else:
                    vertex_offsets = np.zeros(0, dtype=np.uint32)
                words = pack_bricks_bulk(masks, positions, maxes, vertex_offsets)
                brick_rows.append(words)
                row["brick_offset"] = np.uint32(global_brick)
                row["num_bricks"] = np.uint32(len(words))
                row["num_voxels"] = np.uint32(int(counts.sum()))
                block = self._encode_attribute_block(
                    int(counts.sum()), representation_index, stream_records, bias, scale, kind="voxel"
                )
                attribute_blocks.append(block)
                expected["attributes"].append(
                    {
                        "representation_index": representation_index,
                        "kind": "voxel",
                        "stride": stride,
                        "records": int(counts.sum()),
                        "first_record": stream_records,
                        "bytes": block[:1].tobytes(),
                        "last_bytes": block[-1:].tobytes(),
                        "offset": stream_bytes,
                    }
                )
                expected["uvs"].append(
                    {
                        "representation_index": representation_index,
                        "kind": "voxel",
                        "bias": bias.tolist(),
                        "scale": scale.tolist(),
                    }
                )
                expected["brick_tables"].append(
                    {
                        "representation_index": representation_index,
                        "brick_offset": global_brick,
                        "words": words,
                        "masks": masks,
                        "positions": positions,
                        "block_maxes": maxes,
                        "vertex_offsets": vertex_offsets,
                        "voxel_counts": counts,
                        "lod_error": float(voxels.lod_error),
                        "space": self.representation_space[representation_index],
                    }
                )
                expected["brick_rows"].append(
                    {
                        "representation_index": representation_index,
                        "brick_offset": global_brick,
                        "num_bricks": int(len(words)),
                        "num_voxels": int(counts.sum()),
                        "mask_bits": [int(v) for v in counts[:8]],
                        "vertex_offsets": [int(v) for v in vertex_offsets[:8]],
                        "offsets_are_relative": bool(
                            len(vertex_offsets) == 0 or int(vertex_offsets[0]) == 0
                        ),
                        "first_words": [int(v) for v in words[0]] if len(words) else [],
                        "last_words": [int(v) for v in words[-1]] if len(words) else [],
                        "positions": [tuple(int(c) for c in p) for p in positions[:8]],
                        "block_maxes": [tuple(int(c) for c in m) for m in maxes[:8]],
                        "materials": [int(first) for first, _c, _m in ranges],
                        "material_runs": [
                            [int(f), int(c), int(m)] for f, c, m in ranges
                        ],
                        "lod_error": float(voxels.lod_error),
                        "space": self.representation_space[representation_index],
                    }
                )
                # One record per brick, in brick array order across the whole file: what a
                # reader of the brick array has to agree with, lane for lane. The per row
                # summary above is for a caller that asks about a representation; this is for
                # a caller that points at a brick.
                row_offsets = brick_offsets_bulk(masks)
                for brick_index in range(len(words)):
                    expected["bricks"].append(
                        {
                            "representation_index": representation_index,
                            "brick_index_in_row": brick_index,
                            "brick_offset": global_brick + brick_index,
                            "words": [int(v) for v in words[brick_index]],
                            "position": tuple(int(c) for c in positions[brick_index]),
                            "block_max": tuple(int(c) for c in maxes[brick_index]),
                            "mask": int(masks[brick_index]),
                            "vertex_offset": int(vertex_offsets[brick_index]),
                            "voxel_count": int(counts[brick_index]),
                            "offsets": row_offsets[brick_index],
                            "lod_error": float(voxels.lod_error),
                            "space": self.representation_space[representation_index],
                        }
                    )
                for _first, _count, material in ranges:
                    voxel_materials |= 1 << int(material)
                stream_bytes += int(block.size)
                stream_records += int(counts.sum())
                global_brick += int(len(words))

            row["first_material_range"] = np.uint32(first_range)
            row["num_material_ranges"] = np.uint32(len(ranges))
            decode_rows.append(decode)
            representation_rows.append(row)

        # The header's material mask is the OR of what the voxel rows address, and the
        # ranges are the only place a reader can see that (AssemblyTreeResources.h 196).
        self._packed_voxel_materials = int(voxel_materials)
        expected["voxel_materials_mask"] = int(voxel_materials)
        expected["attribute_stride"] = int(stride)
        expected["attribute_bytes"] = int(stream_bytes)
        expected["attribute_records"] = int(stream_records)

        pad = int(getattr(self.faults, "attribute_pad_bytes", 0) or 0)
        if pad:
            # The one legal looking way the stream stops being compact: bytes nobody
            # addresses, after the last row. Every row stays individually readable, so only
            # a reader that counts the end of the stream against its rows can see it, which
            # is why the row is unruled rather than refuse.
            attribute_blocks.append(np.full(pad, 0x5A, dtype=np.uint8))
        arrays.representations = _stack(representation_rows, REPRESENTATION_DTYPE)
        arrays.decode_infos = _stack(decode_rows, DECODE_INFO_DTYPE)
        arrays.material_ranges = _stack(material_range_rows, MATERIAL_RANGE_DTYPE)
        arrays.bricks = (
            np.concatenate([brick_words_to_records(w) for w in brick_rows])
            if brick_rows
            else np.zeros(0, dtype=BRICK_DTYPE)
        )
        arrays.mesh_positions = (
            np.concatenate(mesh_positions, axis=0) if mesh_positions else np.zeros((0, 3), dtype=np.float32)
        )
        arrays.mesh_indices = (
            np.concatenate(mesh_indices, axis=0) if mesh_indices else np.zeros(0, dtype=np.uint32)
        )
        arrays.attributes = (
            np.concatenate([b.reshape(-1) for b in attribute_blocks])
            if attribute_blocks
            else np.zeros(0, dtype=np.uint8)
        )

        # Nodes last: their voxel index list needs the final representation indices.
        # The chain is written fine to coarse whatever the caller listed, which is
        # the whole of the v5 LOD ordering contract for a node. A chain knob can
        # override that for the nodes it names, and only for those: the honest order
        # is computed for every chain, so the manifest can show both side by side.
        voxel_index_list: List[int] = []
        node_rows = []
        chains: Dict[int, List[int]] = {}
        records: Dict[int, Dict[str, object]] = {}
        for node_index, node in enumerate(self.nodes):
            row = np.zeros(1, dtype=NODE_DTYPE)
            row["bounds_min"][0] = np.asarray(node["bounds_min"], dtype=np.float32)
            row["bounds_max"][0] = np.asarray(node["bounds_max"], dtype=np.float32)
            row["lod_sphere"][0] = np.asarray(node["lod_sphere"], dtype=np.float32)
            row["lod_error"] = np.float32(node["lod_error"])
            row["parent_lod_error"] = np.float32(node["parent_lod_error"])
            row["mip_level"] = np.uint32(node["mip_level"])
            row["child0"] = np.uint32(node["child0"])
            row["child1"] = np.uint32(node["child1"])
            row["instance_index"] = np.uint32(node["instance_index"])
            row[NODE_MESH_FIELD] = np.uint32(node[NODE_MESH_FIELD])
            requested = [int(c) for c in node["voxel_representations"]]
            honest = order_voxel_chain(requested, self.voxel_specs)
            chain = self._chain_to_write(node_index, requested, honest)
            chains[node_index] = chain
            record = chain_evidence(chain, requested, self.voxel_specs)
            record["honest_order"] = list(honest)
            record["node"] = node_index
            records[node_index] = record
            row["voxel_index_offset"] = np.uint32(len(voxel_index_list))
            row["voxel_index_count"] = np.uint32(len(chain))
            voxel_index_list.extend(chain)
            node_rows.append(row)
        arrays.nodes = _stack(node_rows, NODE_DTYPE)
        arrays.voxel_representation_indices = np.asarray(voxel_index_list, dtype=np.uint32)
        self.written_chains = chains
        self.chain_records = records
        expected["chains"] = chains
        expected["chain_evidence"] = records

        bounds_min, bounds_max, sphere = self._bounds()
        arrays.bounds_min = bounds_min
        arrays.bounds_max = bounds_max
        arrays.sphere = sphere
        arrays.voxel_materials_mask = self._voxel_materials_mask()
        arrays.expected = expected
        return arrays.as_dict()

    def _encode_attribute_block(
        self,
        count: int,
        representation_index: int,
        first_record: int,
        bias: np.ndarray,
        scale: np.ndarray,
        kind: str = "mesh",
    ):
        # type: (int, int, int, np.ndarray, np.ndarray, str) -> np.ndarray
        """One representation's attribute block, as a (count, stride) uint8 array.

        The field order and the pads are ``appendNormal``, ``appendTangent``,
        ``appendColor`` and ``appendUVs`` in ``Encode/AssemblyTreeEncode.cpp`` 114-154:
        normal is two octahedral bytes then two zeros, tangent the same with the sign in
        the third byte as 0xFF or 0x00, colour is RGBA8, and each UV is two 16 bit values
        little endian. Nothing here is per vertex Python: a bake shaped asset has more than
        a million records and the whole block is a handful of array writes.

        The values are the fixture's own deterministic noise, driven by the element's index
        in the stream, so a test can recompute any record it wants to point at. The colour
        policy is the builder's: a mesh with no vertex colours is white, a voxel is white
        with its NDF anisotropy in A when ``voxel_ndf`` is on and its coverage in B when
        ``voxel_opacity`` is on, which is what the header comment on the attribute array
        (AssemblyTreeResources.h 215-218) states and what the shipped bakes measure.
        """
        stride = self.attribute_stride()
        total = int(count)
        block = np.zeros((total, stride), dtype=np.uint8)
        if not total:
            return block
        rep = int(representation_index)
        rec = np.arange(int(first_record), int(first_record) + total, dtype=np.int64)
        block[:, 0:2] = octahedron_encode_bulk(_unit_vector_bulk(rec + 7 * rep, 11))
        column = NORMAL_BYTES
        if self.has_tangents:
            block[:, column:column + 2] = octahedron_encode_bulk(
                _unit_vector_bulk(rec + 13 * rep, 23)
            )
            block[:, column + 2] = np.where((rec % 2) == 0, 0xFF, 0x00).astype(np.uint8)
            column += TANGENT_BYTES
        block[:, column:column + COLOR_BYTES] = 255
        if kind == "voxel":
            if self.voxel_ndf:
                block[:, column + 3] = (128.0 + _mix_bulk(rec, 43) * 127.0).astype(np.uint8)
            if self.voxel_opacity:
                block[:, column + 2] = (128.0 + _mix_bulk(rec, 47) * 127.0).astype(np.uint8)
        elif self.has_vertex_colors:
            block[:, column + 0] = (_mix_bulk(rec, 31) * 255.0).astype(np.uint8)
            block[:, column + 1] = (_mix_bulk(rec, 37) * 255.0).astype(np.uint8)
            block[:, column + 2] = (_mix_bulk(rec, 41) * 255.0).astype(np.uint8)
            block[:, column + 3] = (128.0 + _mix_bulk(rec, 43) * 127.0).astype(np.uint8)
        column += COLOR_BYTES
        for uv_index in range(self.num_tex_coords):
            for comp in range(2):
                values = _mix_bulk(rec * 8 + uv_index * 2 + comp, 53 + rep)
                q = quantize_uv_bulk(values, float(bias[uv_index][comp]), float(scale[uv_index][comp]))
                block[:, column] = (q & 0xFF).astype(np.uint8)
                block[:, column + 1] = ((q >> 8) & 0xFF).astype(np.uint8)
                column += 2
        if column != stride:
            raise RuntimeError("attribute block is %d bytes wide, the stride says %d" % (column, stride))
        return block

    def _local_bounds(self, representation_index: int):
        # type: (int) -> Tuple[np.ndarray, np.ndarray]
        """The tight part space box of one representation, without touching every point.

        A mesh row's box is a min and a max over its positions. A voxel row's is the union
        of its bricks' occupied extents, and the occupied extent of a 4x4x4 mask is three
        bit tests, so the whole row costs one array of (n, 4, 4, 4) bits rather than one
        Python frame per voxel.
        """
        mesh = self.mesh_specs[representation_index]
        if mesh is not None:
            pts = np.asarray(mesh.positions, dtype=np.float32).reshape(-1, 3)
            if not len(pts):
                return np.zeros(3, np.float32), np.zeros(3, np.float32)
            return pts.min(axis=0), pts.max(axis=0)
        spec = self.voxel_specs[representation_index]
        if spec is None or not spec.bricks:
            return np.zeros(3, np.float32), np.zeros(3, np.float32)
        lo, hi = brick_occupied_extents([b.mask for b in spec.bricks])
        base = np.asarray([b.position for b in spec.bricks], dtype=np.float32).reshape(-1, 3)
        low = (base + lo) * np.float32(spec.lod_error)
        high = (base + hi) * np.float32(spec.lod_error)
        return low.min(axis=0), high.max(axis=0)

    def _bounds(self) -> Tuple[np.ndarray, np.ndarray, np.ndarray]:
        """Header box and sphere: the union of what every node actually places.

        Doing it by corners is not an approximation. An affine map takes a box to a box
        whose extremes are at the image of the eight corners, so the union over the corners
        of every representation a leaf names is the same number as the min and max over
        every transformed vertex, at a cost per placement rather than per point. Assembly
        space rows (a BVH proxy) are already in assembly space and enter directly. The
        result is what node 0's record is then made to state, which is the invariant
        ``core.container`` checks between ``mesh_bounds`` and the root box.
        """
        corners = np.array(
            [
                [float(x), float(y), float(z)]
                for x in (0, 1)
                for y in (0, 1)
                for z in (0, 1)
            ],
            dtype=np.float64,
        )
        bounds = []
        for index in range(len(self.mesh_specs)):
            if self.representation_space[index] == SPACE_ASSEMBLY:
                bounds.append(self._local_bounds(index))
        for node in self.nodes:
            instance = int(node["instance_index"])
            if instance == int(K_INVALID_INDEX):
                continue
            matrix = np.asarray(self.instances[instance]["transform"], dtype=np.float64)
            named = [int(node[NODE_MESH_FIELD])]
            named += [int(v) for v in order_voxel_chain(node["voxel_representations"], self.voxel_specs)]
            for index in named:
                if not 0 <= index < len(self.mesh_specs):
                    continue
                lo, hi = self._local_bounds(index)
                if self.representation_space[index] == SPACE_ASSEMBLY:
                    bounds.append((np.asarray(lo, np.float32), np.asarray(hi, np.float32)))
                    continue
                span = (np.asarray(hi, np.float64) - np.asarray(lo, np.float64)) * corners
                placed = span @ matrix[:, :3].T + matrix[:, 3] + np.asarray(lo, np.float64)
                bounds.append((placed.min(axis=0).astype(np.float32), placed.max(axis=0).astype(np.float32)))
        if not bounds:
            return (
                np.zeros(3, dtype=np.float32),
                np.zeros(3, dtype=np.float32),
                np.array([0.0, 0.0, 0.0, 1.0], dtype=np.float32),
            )
        lows = np.asarray([b[0] for b in bounds], dtype=np.float64)
        highs = np.asarray([b[1] for b in bounds], dtype=np.float64)
        minimum = lows.min(axis=0).astype(np.float32)
        maximum = highs.max(axis=0).astype(np.float32)
        center = ((lows.min(axis=0) + highs.max(axis=0)) * 0.5).astype(np.float32)
        radius = np.float32(
            float(np.sqrt(((lows.min(axis=0) - center) ** 2 + (highs.max(axis=0) - center) ** 2).sum()))
            * 1.001
        )
        return minimum, maximum, np.array([center[0], center[1], center[2], radius], dtype=np.float32)

    def _voxel_materials_mask(self) -> int:
        """``VoxelMaterialsMask`` (AssemblyTreeResources.h 196): materials the voxel rows use.

        pack() collects it while it lays out the material ranges, because the ranges are
        what the mask has to agree with: the header says which names a voxel representation
        addresses, and the ranges of a voxel row are the only place a reader can see that.
        """
        return int(getattr(self, "_packed_voxel_materials", 0))

    def _apply_record_faults(self, arrays, offsets, compress):
        # type: (Dict[str, object], Sequence[Tuple[int, int]], bool) -> Tuple[List[Dict[str, object]], List[Dict[str, object]], List[Dict[str, object]]]
        """Move one lane of one record, or one word of the voxel index array.

        The edit is applied to the packed arrays, so it survives into the bytes whatever
        the builder decided while packing, and it is read back out of the same array to
        prove it landed. Each record carries the payload offset and, for a raw container,
        the file offset, so a test asserts on a byte rather than on a field name. Five
        families share this pass because they share that contract: the node record, the
        index array word, the representation record, the material range and the brick.

        The representation, range and brick families are new with v5, and their default
        target comes from the packed table rather than from the tree: which row is a voxel
        row, which range is the last of its row and which brick is the first of its row are
        facts about the bytes, so a kind name means the same thing on the default asset and
        on the bake shaped one.
        """
        faults = self.faults if isinstance(self.faults, Faults) else Faults()
        faults.resolve_records(arrays)
        nodes_base = offsets[SLOT_NODES][0]
        chain_base = offsets[SLOT_VOXEL_REPRESENTATION_INDICES][0]
        node_rows = arrays["nodes"]
        chain_words = arrays["voxel_representation_indices"]
        rep_count = len(arrays["representations"])
        node_edits: List[Dict[str, object]] = []
        for entry in faults.node_fields:
            index, lane, value = int(entry[0]), str(entry[1]), int(entry[2])
            if not 0 <= index < len(node_rows):
                raise ValueError("node_fields names node %d of a %d node tree" % (index, len(node_rows)))
            if lane not in NODE_FIELD_BYTES:
                raise ValueError("node_fields cannot move lane %r" % (lane,))
            clean = int(node_rows[index][lane])
            node_rows[index][lane] = np.uint32(value & 0xFFFFFFFF)
            if int(node_rows[index][lane]) != (value & 0xFFFFFFFF):
                raise RuntimeError("node field edit did not land on node %d lane %s" % (index, lane))
            if lane in self.nodes[index]:
                # Keep the manifest's node view and the bytes telling the same story, so
                # a caller that reads manifest["nodes"] sees the file it is about to hand
                # a reader. A lane the tree never set is not restated here.
                self.nodes[index][lane] = np.uint32(value & 0xFFFFFFFF)
            lane_offset = HEADER_SIZE + nodes_base + index * NODE_DTYPE.itemsize + int(NODE_FIELD_BYTES[lane])
            node_edits.append(
                {
                    "kind": "node_field",
                    "fault": faults.kind,
                    "node": index,
                    "field": lane,
                    "clean_value": clean,
                    "written_value": int(node_rows[index][lane]),
                    # Where in the node record, and where the record starts: both are
                    # needed to read the lane back without recomputing the record layout.
                    "node_record_offset": HEADER_SIZE + nodes_base + index * NODE_DTYPE.itemsize,
                    "lane_offset_in_record": int(NODE_FIELD_BYTES[lane]),
                    "width": 4,
                    "payload_offset": nodes_base + index * NODE_DTYPE.itemsize + int(NODE_FIELD_BYTES[lane]),
                    "file_offset": None if compress else lane_offset,
                    "hex": struct.pack("<I", int(node_rows[index][lane])).hex(),
                    "names_row_past_table": bool(
                        lane == NODE_MESH_FIELD and value >= rep_count
                    ) if lane == NODE_MESH_FIELD else None,
                    "representation_count": rep_count,
                    "index_array_length": int(len(chain_words)),
                }
            )
        index_edits: List[Dict[str, object]] = []
        for entry in faults.index_words:
            position, value = int(entry[0]), int(entry[1])
            if not 0 <= position < len(chain_words):
                raise ValueError(
                    "index_words names position %d of a %d word array" % (position, len(chain_words))
                )
            clean = int(chain_words[position])
            chain_words[position] = np.uint32(value & 0xFFFFFFFF)
            if int(chain_words[position]) != (value & 0xFFFFFFFF):
                raise RuntimeError("index word edit did not land at %d" % position)
            index_edits.append(
                {
                    "kind": "index_word",
                    "fault": faults.kind,
                    "position": position,
                    "clean_value": clean,
                    "written_value": int(chain_words[position]),
                    "node": self._span_owner(position),
                    "clean_is_mesh_row": _row_is_mesh(arrays["representations"], clean, rep_count),
                    "written_is_mesh_row": _row_is_mesh(arrays["representations"], value, rep_count),
                    "written_lod_error": (
                        float(arrays["representations"][value]["lod_error"])
                        if 0 <= value < rep_count else None
                    ),
                    "past_the_table": bool(value >= rep_count),
                    "payload_offset": chain_base + position * 4,
                    "file_offset": None if compress else HEADER_SIZE + chain_base + position * 4,
                    "width": 4,
                    "hex": struct.pack("<I", int(chain_words[position])).hex(),
                    "representation_count": rep_count,
                }
            )
        record_edits: List[Dict[str, object]] = []
        rows = arrays["representations"]
        ranges = arrays["material_ranges"]
        bricks = arrays["bricks"]
        info_count = len(arrays["decode_infos"])
        index_count = len(arrays["mesh_indices"])
        position_count = len(arrays["mesh_positions"])
        attribute_bytes = len(arrays["attributes"])
        rows_base = offsets[SLOT_REPRESENTATIONS][0]
        ranges_base = offsets[SLOT_MATERIAL_RANGES][0]
        bricks_base = offsets[SLOT_BRICKS][0]
        context = {
            "representation_count": int(len(rows)),
            "material_range_count": int(len(ranges)),
            "decode_info_count": int(info_count),
            "mesh_index_count": int(index_count),
            "mesh_position_count": int(position_count),
            "brick_count": int(len(bricks)),
            "attribute_bytes": int(attribute_bytes),
        }
        for entry in faults.rep_fields:
            index, lane, value = int(entry[0]), str(entry[1]), entry[2]
            if not 0 <= index < len(rows):
                raise ValueError(
                    "rep_fields names representation %d of a %d row table" % (index, len(rows))
                )
            clean, landed, packed = _edit_record_lane(
                rows, index, lane, value, REPRESENTATION_DTYPE, REPRESENTATION_BYTES
            )
            record_edits.append(
                _record_edit_evidence(
                    "representation_field", faults.kind, {"representation": index},
                    "representation", index, lane, clean, landed, packed,
                    rows_base, index, int(REPRESENTATION_DTYPE.itemsize),
                    int(REPRESENTATION_BYTES[lane]), compress,
                    dict(context, representation_type=int(rows[index]["type"]),
                         representation_num_verts=int(rows[index]["num_verts"]),
                         representation_num_voxels=int(rows[index]["num_voxels"]),
                         attribute_stride=int(rows[index]["attribute_stride"]))
                )
            )
        for entry in faults.range_fields:
            index, lane, value = int(entry[0]), str(entry[1]), int(entry[2])
            if not 0 <= index < len(ranges):
                raise ValueError(
                    "range_fields names range %d of a %d range table" % (index, len(ranges))
                )
            clean, landed, packed = _edit_record_lane(
                ranges, index, lane, value, MATERIAL_RANGE_DTYPE, RANGE_FIELD_BYTES
            )
            record_edits.append(
                _record_edit_evidence(
                    "material_range_field", faults.kind,
                    {"range": index, "owner": _row_of_range(rows, index)},
                    "range", index, lane, clean, landed, packed,
                    ranges_base, index, int(MATERIAL_RANGE_DTYPE.itemsize),
                    int(RANGE_FIELD_BYTES[lane]), compress,
                    dict(context, tiles_to=int(_row_element_end(rows, _row_of_range(rows, index)) or 0))
                )
            )
        for brick, word, value in faults.brick_word_edits:
            if not 0 <= int(brick) < len(bricks):
                raise ValueError(
                    "brick_words names brick %d of a %d brick array" % (brick, len(bricks))
                )
            index = int(brick)
            lane, sub = Faults.BRICK_WORD_BYTES[int(word)]
            clean, landed, packed = _edit_brick_word(bricks, index, lane, sub, value)
            owner = _row_of_brick(rows, index)
            words = [
                int(bricks[index]["voxel_mask"][0]), int(bricks[index]["voxel_mask"][1]),
                int(bricks[index]["position_and_max"][0]), int(bricks[index]["position_and_max"][1]),
                int(bricks[index]["vertex_offset"]),
            ]
            record_edits.append(
                _record_edit_evidence(
                    "brick_word", faults.kind,
                    {"brick": index, "word": Faults.BRICK_WORD_NAMES[int(word)], "owner": owner},
                    "brick", index, Faults.BRICK_WORD_NAMES[int(word)], clean, landed, packed,
                    bricks_base, index, int(BRICK_DTYPE.itemsize), int(Faults.BRICK_WORD_AT[int(word)]), compress,
                    dict(
                        context,
                        owner_vertex_offset=int(rows[owner]["attribute_offset"]) if owner is not None else None,
                        unpacked=unpack_brick_words(words),
                    )
                )
            )
        return node_edits, index_edits, record_edits

    def _span_owner(self, position):
        # type: (int) -> Optional[int]
        """Which node's span the given index array word belongs to, before any edit."""
        cursor = 0
        for index, node in enumerate(self.nodes):
            length = len(order_voxel_chain(node["voxel_representations"], self.voxel_specs))
            if cursor <= position < cursor + length:
                return index
            cursor += length
        return None

    def _apply_header_faults(self, header, counts, num_materials, compress):
        # type: (bytearray, List[int], int, bool) -> Tuple[List[Dict[str, object]], int]
        """Move the header's claims about the blob, and about compression.

        Returns the byte edits and the num_materials the header now carries, so the
        manifest states the bytes rather than the intention. The counts list is edited in
        place and the two header fields are rewritten from it before any evidence is
        captured, so every ``hex`` below is the byte the reader will find.
        """
        faults = self.faults
        counts_offset = HEADER_FIELD_OFFSETS["counts"]
        materials_offset = HEADER_FIELD_OFFSETS["num_materials"]
        clean_counts = [int(c) for c in counts]
        claimed_materials = int(num_materials)
        moved: Dict[str, Dict[str, object]] = {}
        if faults.counts_extra_bytes:
            slot = int(faults.counts_slot)
            counts[slot] = clean_counts[slot] + faults.counts_extra_bytes
            moved["counts_claim_past_payload"] = {
                "field": "counts",
                "slot": slot,
                "array": ARRAY_NAMES[slot],
                "element_size": int(ELEMENT_SIZES[slot]),
                "clean_value": clean_counts[slot],
                "extra_bytes": faults.counts_extra_bytes,
            }
        if faults.name_blob_claims_too_large:
            counts[0] = MAX_MATERIAL_NAME_BLOB + 1
            moved["name_blob_too_large"] = {
                "field": "counts",
                "clean_value": clean_counts[0],
                "limit": MAX_MATERIAL_NAME_BLOB,
            }
        if faults.num_materials_extra:
            claimed_materials = int(num_materials) + faults.num_materials_extra
            moved["num_materials_past_blob"] = {
                "field": "num_materials",
                "clean_value": int(num_materials),
                "extra": faults.num_materials_extra,
            }
        write_header_field(header, "counts", *[int(c) for c in counts])
        write_header_field(header, "num_materials", claimed_materials)
        out: List[Dict[str, object]] = []
        for kind, note in moved.items():
            # The counts field is the whole eleven word table; the word that moved is the
            # one the note names, so the evidence points at four bytes there and at the
            # full lane everywhere else.
            slot = int(note.get("slot", 0)) if note["field"] == "counts" else 0
            at = counts_offset + slot * 4 if note["field"] == "counts" else materials_offset
            width = 4 if note["field"] == "counts" else struct.calcsize(HEADER_FIELD_FORMATS[note["field"]])
            out.append(
                {
                    "kind": kind,
                    "field": note["field"],
                    "array_slot": slot if note["field"] == "counts" else None,
                    "array_name": note.get("array") if note["field"] == "counts" else None,
                    "element_size": note.get("element_size") if note["field"] == "counts" else None,
                    "offset": at,
                    "width": width,
                    "clean_value": note["clean_value"],
                    "written_value": (
                        int(counts[slot]) if note["field"] == "counts" else claimed_materials
                    ),
                    "blob_bytes": clean_counts[0],
                    "extra_bytes": note.get("extra_bytes"),
                    "extra_materials": note.get("extra"),
                    "limit": note.get("limit"),
                    "hex": bytes(header[at: at + width]).hex(),
                }
            )
        if faults.compressed_flag_without_frame and not compress:
            offset = HEADER_FIELD_OFFSETS["flags"]
            clean = read_header_field(header, "flags")[0]
            write_header_field(header, "flags", int(clean) | FLAG_COMPRESSED)
            out.append(
                {
                    "kind": "compressed_flag_without_frame",
                    "field": "flags",
                    "offset": offset,
                    "width": struct.calcsize(HEADER_FIELD_FORMATS["flags"]),
                    "clean_value": int(clean),
                    "written_value": read_header_field(header, "flags")[0],
                    "bit": FLAG_COMPRESSED,
                    "payload_is_a_frame": False,
                    "hex": bytes(header[offset:][:4]).hex(),
                }
            )
        if faults.header_tail_bytes:
            # The four bytes the header struct pads itself out with. The writer zeroes them
            # and no reader reads them, which is the whole content of the unruled row.
            at = HEADER_FIELD_OFFSETS["header_tail"]
            write_header_field(header, "header_tail", struct.pack("<I", int(faults.header_tail_bytes)))
            out.append(
                {
                    "kind": "header_tail_nonzero",
                    "field": "header_tail",
                    "offset": at,
                    "width": HEADER_TAIL_BYTES,
                    "clean_value": 0,
                    "written_value": int(faults.header_tail_bytes),
                    "hex": bytes(header[at: at + HEADER_TAIL_BYTES]).hex(),
                }
            )
        return out, claimed_materials

    def _chain_facts_from_arrays(self, arrays):
        # type: (Dict[str, object]) -> List[Dict[str, object]]
        """The ladder facts of every span, read off the arrays that go into the file.

        Called after any reference fault, so what it reports is the order the container
        will state rather than the order the tree intended. ``chain_facts`` takes the two
        row questions a reader has, which is why this works for a span that names a mesh
        row or a row that is not there.
        """
        rows = arrays["representations"]
        total = len(rows)
        words = arrays["voxel_representation_indices"]
        nodes = arrays["nodes"]

        def error_of(entry):
            return None if not 0 <= int(entry) < total else float(rows[int(entry)]["lod_error"])

        def voxel_of(entry):
            return bool(
                0 <= int(entry) < total
                and int(rows[int(entry)]["type"]) == REPRESENTATION_TYPE_VOXEL
            )

        out = []
        for index in range(len(nodes)):
            start = int(nodes[index]["voxel_index_offset"])
            count = int(nodes[index]["voxel_index_count"])
            entries = [int(w) for w in words[max(start, 0): min(start + count, len(words))]] if count > 0 else []
            facts = chain_facts(entries, error_of, voxel_of)
            facts["node"] = index
            facts["span"] = [start, count]
            facts["span_reaches"] = bool(start + count > len(words))
            facts["leaf"] = bool(int(nodes[index]["child0"]) == int(K_INVALID_INDEX))
            mesh = int(nodes[index][NODE_MESH_FIELD])
            facts["mesh_row"] = None if mesh == int(K_INVALID_INDEX) else mesh
            facts["mesh_row_is_mesh"] = (
                None if facts["mesh_row"] is None else not voxel_of(mesh)
            )
            # docs/CONTRACT.md 10.79: the reply list of a leaf is its voxel chain with the
            # mesh row appended after every level. Neither end of that list is an end of
            # the ladder, and this record is what a test compares a reader's list to.
            reply = list(entries) + ([mesh] if facts["mesh_row"] is not None else [])
            reply_errors = [error_of(e) for e in reply]
            falls = [
                [p, reply[p + 1]]
                for p, (a, b) in enumerate(zip(reply_errors, reply_errors[1:]))
                if a is not None and b is not None and b < a
            ]
            facts["reply_list"] = reply
            facts["reply_list_errors"] = reply_errors
            facts["reply_list_monotonic"] = not falls
            facts["reply_list_descends_at"] = falls
            out.append(facts)
        return out

    def write(self, path: str, compress: bool = False) -> Dict[str, object]:
        # A frame truncation knob needs a frame to truncate, so it implies compression whatever
        # the caller asked for: the row is about the payload stopping short, and a caller who
        # wanted the unframed spelling of the same claim uses compressed_flag_without_frame.
        if int(getattr(self.faults, "frame_truncated_bytes", 0) or 0):
            compress = True
        # A reference fault needs the built tree to name its target, so it resolves
        # here rather than at Faults construction: the same kind name has to work on
        # the default asset and on the bake shaped one, where the leaf is a different
        # node. Explicit targets win, so an assertion never gets a moved node id.
        self.faults.resolve(self)
        arrays = self.pack()
        # A list, not a tuple: a blob claim moves one slot of the table after the header is
        # written, and the array table the header carries has to be the same eleven numbers.
        counts = [len(arrays[PACK_KEYS[slot]]) for slot in range(ARRAY_COUNT)]
        clean_counts = list(counts)
        offsets = payload_offsets(counts)
        node_edits, index_edits, record_edits = self._apply_record_faults(
            arrays, offsets, bool(compress)
        )
        payload_bytes = bytearray()
        for slot in range(ARRAY_COUNT):
            value = arrays[PACK_KEYS[slot]]
            if slot == SLOT_MATERIAL_NAMES:
                payload_bytes.extend(value)
            else:
                payload_bytes.extend(np.asarray(value).tobytes(order="C"))
        if len(payload_bytes) != sum(c * e for c, e in zip(counts, ELEMENT_SIZES)):
            raise RuntimeError("payload length does not match the array table")
        offsets = payload_offsets(counts)

        faults = self.faults if isinstance(self.faults, Faults) else Faults()
        clean_flags = FLAG_COMPRESSED if compress else 0
        written_payload = bytes(payload_bytes)
        if compress:
            frame = try_compress(written_payload)
            if frame is None:
                raise RuntimeError("lz4 is not importable, cannot write a compressed asset")
            written_payload = frame

        # The three byte level knobs fire here and nowhere else: a clean builder
        # ANDs in nothing, so its file is byte for byte what it was before knobs
        # existed. Each edit is recorded with the header offset it came from, so the
        # manifest points at real bytes instead of restating an intention.
        clean_mask = int(self._voxel_materials_mask())
        num_materials = len(self.material_names)
        mask_extra = 0
        if faults.mask_bits_above_num_materials:
            if num_materials + faults.mask_bits_above_num_materials > 64:
                raise ValueError(
                    "voxel_materials_mask is a u64: %d bits above num_materials=%d does not fit"
                    % (faults.mask_bits_above_num_materials, num_materials)
                )
            mask_extra = ((1 << faults.mask_bits_above_num_materials) - 1) << num_materials
        mask = clean_mask | mask_extra
        flags = clean_flags | faults.unknown_flag_bits

        header = bytearray(b"\x00" * HEADER_SIZE)
        # Every offset comes from HEADER_FIELDS, the same table read_back unpacks,
        # so the writer and the checker cannot drift from each other. The v3
        # ``builder_version`` lane and ``max_cluster_bricks`` are gone from the format:
        # there is nowhere in 168 bytes to put them.
        write_header_field(header, "magic", MAGIC)
        write_header_field(header, "container_version", CONTAINER_VERSION)
        write_header_field(header, "format_version", FORMAT_VERSION)
        write_header_field(header, "flags", flags)
        write_header_field(header, "payload_size", len(payload_bytes))
        write_header_field(header, "voxel_materials_mask", mask)
        write_header_field(header, "num_rays", self.num_rays)
        write_header_field(header, "ray_backup", self.ray_backup)
        write_header_field(header, "separable", self.separable)
        write_header_field(header, "voxel_ndf", self.voxel_ndf)
        write_header_field(header, "voxel_opacity", self.voxel_opacity)
        write_header_field(header, "normal_precision", self.normal_precision)
        write_header_field(header, "normal_bits", NORMAL_BITS)
        write_header_field(header, "uv_bits", UV_BITS)
        write_header_field(header, "num_tex_coords", self.num_tex_coords)
        write_header_field(header, "has_tangents", 1 if self.has_tangents else 0)
        write_header_field(header, "has_vertex_colors", 1 if self.has_vertex_colors else 0)
        write_header_field(header, "mesh_bounds_min", *[float(v) for v in arrays["bounds_min"]])
        write_header_field(header, "mesh_bounds_max", *[float(v) for v in arrays["bounds_max"]])
        write_header_field(header, "mesh_sphere", *[float(v) for v in arrays["sphere"]])
        write_header_field(header, "num_materials", num_materials)
        write_header_field(header, "counts", *counts)
        # The blob and compression claims move after the header is laid down, because the
        # point of all four is a header that disagrees with the payload under it: payload_size
        # and the bytes on disk stay the honest ones, and only the claim changes. The
        # evidence is captured from the rewritten header, so it quotes the file.
        header_edits, claimed_materials = self._apply_header_faults(
            header, counts, num_materials, bool(compress)
        )
        # The framed spelling of the same lie. ``compressed_flag_without_frame`` is a claim
        # about the payload, so on a container that really does hold a frame the only way to
        # make the flags lane false is for the frame to stop short: same answer from a reader
        # (the stream does not decode), different bytes, and both are recorded as evidence.
        frame_cut = int(faults.frame_truncated_bytes or 0)
        if faults.compressed_flag_without_frame and compress:
            frame_cut = frame_cut or FRAME_TRUNCATE_BYTES
        if frame_cut:
            if len(written_payload) <= frame_cut:
                raise RuntimeError(
                    "the frame holds %d bytes, which is not enough to truncate by %d"
                    % (len(written_payload), frame_cut)
                )
            dropped = written_payload[-frame_cut:]
            written_payload = written_payload[:-frame_cut]
            header_edits.append(
                {
                    "kind": "frame_truncated",
                    "fault": faults.kind,
                    "field": "payload_frame",
                    "offset": HEADER_SIZE + len(written_payload),
                    "width": frame_cut,
                    # A frame has no per byte clean value worth quoting: the defect is the
                    # missing end mark, so the evidence names the bytes that are not there.
                    "clean_value": 0,
                    "written_value": 0,
                    "dropped_hex": dropped.hex(),
                    "hex": "",
                    "declared_payload_size": len(payload_bytes),
                    "frame_bytes_on_disk": len(written_payload),
                }
            )
        # The manifest states the bytes, so the two values a header fault moves are read
        # back out of the header rather than restated from the intention.
        flags = int(read_header_field(header, "flags")[0])
        if len(header) != HEADER_SIZE:
            raise RuntimeError("header is not %d bytes" % HEADER_SIZE)

        tail = bytes(bytearray(0xA5 for _ in range(faults.tail_bytes)))
        directory = os.path.dirname(os.path.abspath(path))
        if directory:
            os.makedirs(directory, exist_ok=True)
        with open(path, "wb") as handle:
            handle.write(bytes(header))
            handle.write(written_payload)
            # The container has no field for this: payload_size still counts exactly
            # the array table, so the reader sees bytes it never asked for.
            if tail:
                handle.write(tail)

        byte_edits: List[Dict[str, object]] = []
        byte_edits.extend(header_edits)
        byte_edits.extend(node_edits)
        byte_edits.extend(index_edits)
        byte_edits.extend(record_edits)
        if faults.unknown_flag_bits:
            byte_edits.append(
                {
                    "kind": "unknown_flag_bits",
                    "field": "flags",
                    "offset": HEADER_FIELD_OFFSETS["flags"],
                    "width": struct.calcsize(HEADER_FIELD_FORMATS["flags"]),
                    "clean_value": clean_flags,
                    "written_value": flags,
                    "unknown_bits": faults.unknown_flag_bits,
                    "hex": bytes(header[HEADER_FIELD_OFFSETS["flags"]:][:4]).hex(),
                }
            )
        if mask_extra:
            byte_edits.append(
                {
                    "kind": "mask_bits_above_num_materials",
                    "field": "voxel_materials_mask",
                    "offset": HEADER_FIELD_OFFSETS["voxel_materials_mask"],
                    "width": struct.calcsize(HEADER_FIELD_FORMATS["voxel_materials_mask"]),
                    "clean_value": clean_mask,
                    "written_value": mask,
                    "extra_bits": [num_materials + i for i in range(faults.mask_bits_above_num_materials)],
                    "num_materials": num_materials,
                    "hex": bytes(header[HEADER_FIELD_OFFSETS["voxel_materials_mask"]:][:8]).hex(),
                }
            )
        if tail:
            byte_edits.append(
                {
                    "kind": "tail_bytes",
                    "field": None,
                    "offset": HEADER_SIZE + len(written_payload),
                    "width": len(tail),
                    "payload_size_field": HEADER_FIELD_OFFSETS["payload_size"],
                    "declared_payload_size": len(payload_bytes),
                    "on_disk_payload_size": len(written_payload),
                    "clean_value": 0,
                    "written_value": len(tail),
                    "hex": tail[:16].hex(),
                }
            )

        chain_deviations: List[Dict[str, object]] = []
        nodes_base = offsets[SLOT_NODES][0]
        chain_base = offsets[SLOT_VOXEL_REPRESENTATION_INDICES][0]
        for index in range(len(arrays["nodes"])):
            record = self.chain_records[index]
            if list(record["written"]) == list(record["honest_order"]):
                continue
            row = arrays["nodes"][index]
            span = int(row["voxel_index_offset"])
            length = int(row["voxel_index_count"])
            raw_span = payload_bytes[chain_base + span * 4 : chain_base + span * 4 + length * 4]
            record_offset = HEADER_SIZE + nodes_base + index * NODE_DTYPE.itemsize
            chain_offset = chain_base + span * 4
            chain_deviations.append(
                {
                    "kind": "descending_chain" if record["direction"] == "descending" else "chain_order",
                    "node": index,
                    "written": list(record["written"]),
                    "requested": list(record["requested"]),
                    "honest": list(record["honest_order"]),
                    "lod_errors": list(record["lod_errors"]),
                    "direction": record["direction"],
                    "node_record_offset": record_offset,
                    "voxel_index_offset_field_offset": record_offset + NODE_FIELD_BYTES["voxel_index_offset"],
                    "chain_payload_offset": chain_offset,
                    # Raw payload coordinates when the frame is compressed: the bytes
                    # below are not at this file offset on disk.
                    "chain_file_offset": None if compress else HEADER_SIZE + chain_offset,
                    "chain_word_hex": raw_span.hex(),
                    "chain_indices": [int(v) for v in np.frombuffer(bytes(raw_span), dtype=np.uint32)],
                }
            )

        # What the bytes say about order, per node, plus the asset wide summary a test
        # wants when it is asking "does anything in this file make an end of the ladder
        # ambiguous". Both are after any reference fault, so the summary is a statement
        # about the file rather than about the intention.
        facts = self._chain_facts_from_arrays(arrays)
        span_descents = [f["node"] for f in facts if not f["monotonic"]]
        reply_descents = [f["node"] for f in facts if not f["reply_list_monotonic"]]
        order_report = {
            "nodes_with_descending_span": span_descents,
            "nodes_with_descending_reply_list": reply_descents,
            "spans_naming_a_mesh_row": [f["node"] for f in facts if f["mesh_rows"]],
            "spans_reaching_past_the_array": [f["node"] for f in facts if f["span_reaches"]],
            "spans_naming_a_missing_row": [f["node"] for f in facts if f["missing_entries"]],
            "leaves_without_a_mesh": [f["node"] for f in facts if f["leaf"] and f["mesh_row"] is None],
            "empty_spans": [f["node"] for f in facts if f["span"][1] <= 0],
            "ends_agree_on_every_span": all(f["ends_agree"] for f in facts),
            "reply_list_ends_are_not_ladder_ends": bool(reply_descents),
        }

        declared = faults.active()
        if frame_cut:
            # The cut is a property of the bytes on disk, whether the caller asked for it by name
            # or got it as the framed spelling of the flags claim, so the declaration states what
            # was actually done rather than what was asked.
            declared["frame_truncated_bytes"] = int(frame_cut)
        fault_evidence = {
            "kind": faults.kind,
            "declared": declared,
            "expectation": faults.expectation(),
            "expectation_table": dict(sorted(FAULT_EXPECTATIONS.items())),
            "honest": not declared,
            "byte_edits": byte_edits,
            "chain_deviations": chain_deviations,
            # The two reference fault families, split out so a test can find its node
            # without walking every byte edit. Also in byte_edits, with the same offsets.
            "node_field_edits": node_edits,
            "index_word_edits": index_edits,
            # The v5 families: a lane of a representation record, of a material range, or
            # of a brick word, each with the byte it moved.
            "record_field_edits": record_edits,
            "header_claim_edits": header_edits,
            "breaks_fixture_reader": faults.breaks_fixture_reader(),
            # The clean array table, so a blob claim can be compared to what the payload
            # actually holds without a second reader.
            "clean_counts": dict(zip(ARRAY_NAMES, clean_counts)),
            "num_materials_clean": int(num_materials),
            "num_materials_claimed": int(claimed_materials),
            "compressed": bool(compress),
            "header_size": HEADER_SIZE,
            "declared_payload_size": len(payload_bytes),
            "on_disk_payload_size": len(written_payload),
            "tail_bytes": len(tail),
            "file_size": os.path.getsize(path),
            # Where every array starts in the payload, so a test can point at the
            # byte it means without recomputing the table.
            "array_offsets": {
                array_name(slot): [offsets[slot][0], offsets[slot][1]] for slot in range(ARRAY_COUNT)
            },
            # Per node, from the arrays that went into the file: kinds, errors, steps,
            # tie groups, the reply list with the mesh row appended, and where it falls.
            "chain_facts": facts,
            "order_report": order_report,
            "offsets_are": (
                "raw payload coordinates; the payload is LZ4 framed on disk"
                if compress
                else "file coordinates (header + payload)"
            ),
        }

        manifest = {
            "path": os.path.abspath(path).replace("\\", "/"),
            "file_size": os.path.getsize(path),
            "container_version": CONTAINER_VERSION,
            "format_version": FORMAT_VERSION,
            "header_size": HEADER_SIZE,
            "compressed": bool(compress),
            "flags": flags,
            "payload_size": len(payload_bytes),
            # What the byte and chain knobs did to this file, with offsets. Empty
            # byte_edits and chain_deviations and honest=True is the honest case.
            "faults": fault_evidence,
            "num_materials": int(claimed_materials),
            "num_materials_honest": int(num_materials),
            "material_names": list(self.material_names),
            "num_tex_coords": self.num_tex_coords,
            "has_tangents": self.has_tangents,
            "has_vertex_colors": self.has_vertex_colors,
            "num_rays": self.num_rays,
            "voxel_ndf": self.voxel_ndf,
            "normal_precision": self.normal_precision,
            "separable": self.separable,
            "voxel_opacity": self.voxel_opacity,
            # One stride for the file: mesh vertices and voxels share the stream (h 79-80).
            "attribute_stride": self.attribute_stride(),
            "counts": dict(zip(ARRAY_NAMES, [int(c) for c in counts])),
            "arrays": arrays,
            "bounds_min": [float(v) for v in arrays["bounds_min"]],
            "bounds_max": [float(v) for v in arrays["bounds_max"]],
            "lod_sphere": [float(v) for v in arrays["sphere"]],
            # The value in the bytes, which is the clean mask OR the knob's bits.
            "voxel_materials_mask": int(mask),
            "voxel_materials_mask_clean": int(clean_mask),
            "bricks": arrays["expected"]["bricks"],
            "brick_rows": arrays["expected"]["brick_rows"],
            "brick_tables": arrays["expected"]["brick_tables"],
            "attributes": arrays["expected"]["attributes"],
            "decode_infos": arrays["expected"]["uvs"],
            "representation_space": list(self.representation_space),
            # Grouped by the mesh representation index: v5 stores no source-mesh table,
            # so this is the fixture's own note about which representations came
            # from one source mesh.
            "groups": [
                {"mesh_representation": int(g["mesh_representation"]), "voxel_representations": [int(c) for c in g["voxel_representations"]]}
                for g in self.groups
            ],
            # The order the bytes carry: fine to coarse, LOD0 first, unless a chain
            # knob said otherwise (manifest["faults"] says when).
            "node_voxel_chains": [self.written_chains[i] for i in range(len(self.nodes))],
            # Per node: the written order, the requested order, the errors, the LOD
            # number each representation got, and the tie groups with the entry the smallest
            # LOD number picks. See chain_evidence.
            "chain_evidence": [self.chain_records[i] for i in range(len(self.nodes))],
            # The same thing flattened for the cases that only want the ranking:
            # node index -> {representation index -> LOD number}.
            "node_lod_numbers": [dict(self.chain_records[i]["lod_numbers"]) for i in range(len(self.nodes))],
            "nodes": [
                {
                    "index": int(i),
                    "leaf": bool(int(n["child0"]) == int(K_INVALID_INDEX)),
                    "instance_index": int(n["instance_index"]),
                    # One key, in the A122 spelling.
                    "mesh_representation_index": int(n[NODE_MESH_FIELD]),
                    "voxel_representations": list(self.written_chains[i]),
                    "voxel_representations_requested": [int(c) for c in n["voxel_representations"]],
                    "lod_errors": list(self.chain_records[i]["lod_errors"]),
                    "tie_groups": list(self.chain_records[i]["tie_groups"]),
                }
                for i, n in enumerate(self.nodes)
            ],
            # What a placement draws, derived the way a reader must derive it:
            # from the leaf nodes that name the instance.
            "instance_uses": [self.representations_of_instance(i) for i in range(len(self.instances))],
        }
        return manifest


class _EmptyArrays(object):
    """The eleven payload arrays of ``ARRAY_NAMES``, empty, plus the two header boxes.

    A caller that wants to write one array of its own starts here, so the slot order
    never has to be repeated: ``as_dict`` answers the published names, and a retired
    name is not in it.
    """

    def __init__(self) -> None:
        self.material_blob = b""
        self.instances = np.zeros(0, dtype=INSTANCE_DTYPE)
        self.nodes = np.zeros(0, dtype=NODE_DTYPE)
        self.voxel_representation_indices = np.zeros(0, dtype=np.uint32)
        self.representations = np.zeros(0, dtype=REPRESENTATION_DTYPE)
        self.material_ranges = np.zeros(0, dtype=MATERIAL_RANGE_DTYPE)
        self.decode_infos = np.zeros(0, dtype=DECODE_INFO_DTYPE)
        self.mesh_positions = np.zeros((0, 3), dtype=np.float32)
        self.mesh_indices = np.zeros(0, dtype=np.uint32)
        self.bricks = np.zeros(0, dtype=BRICK_DTYPE)
        self.attributes = np.zeros(0, dtype=np.uint8)
        self.bounds_min = np.zeros(3, dtype=np.float32)
        self.bounds_max = np.zeros(3, dtype=np.float32)
        self.sphere = np.zeros(4, dtype=np.float32)
        self.voxel_materials_mask = 0
        self.expected: Dict[str, object] = {}

    def as_dict(self) -> Dict[str, object]:
        return {
            "material_blob": self.material_blob,
            "instances": self.instances,
            "nodes": self.nodes,
            "voxel_representation_indices": self.voxel_representation_indices,
            "representations": self.representations,
            "material_ranges": self.material_ranges,
            "decode_infos": self.decode_infos,
            "mesh_positions": self.mesh_positions,
            "mesh_indices": self.mesh_indices,
            "bricks": self.bricks,
            "attributes": self.attributes,
            "bounds_min": self.bounds_min,
            "bounds_max": self.bounds_max,
            "sphere": self.sphere,
            "voxel_materials_mask": self.voxel_materials_mask,
            "expected": self.expected,
        }


# -----------------------------------------------------------------------------
# helpers
# -----------------------------------------------------------------------------


def pack_material_names(names: Sequence[str]) -> bytes:
    blob = bytearray()
    for name in names:
        blob.extend(name.encode("ascii"))
        blob.append(0)
    while len(blob) % 4:
        blob.append(0)
    return bytes(blob)


def unpack_material_names(blob: bytes, count: int) -> List[str]:
    names: List[str] = []
    position = 0
    for _ in range(count):
        end = blob.index(0, position)
        names.append(blob[position:end].decode("ascii"))
        position = end + 1
    return names


def _stack(rows: List[np.ndarray], dtype: np.dtype) -> np.ndarray:
    if not rows:
        return np.zeros(0, dtype=dtype)
    return np.concatenate(rows, axis=0)


def mesh_indices_size(rows: List[np.ndarray]) -> int:
    total = 0
    for row in rows:
        total += int(row.size)
    return total


def _brick_prefix(bricks: Sequence[BrickSpec], index: int) -> int:
    total = 0
    for brick in bricks[:index]:
        total += bin(brick.mask).count("1")
    return total


def _runs_from_elements(values: Sequence[int]) -> List[Tuple[int, int, int]]:
    runs: List[Tuple[int, int, int]] = []
    for index, value in enumerate(values):
        if runs and runs[-1][2] == int(value):
            runs[-1] = (runs[-1][0], runs[-1][1] + 1, runs[-1][2])
        else:
            runs.append((index, 1, int(value)))
    return runs


def _decode_info_for(representation_index: int, num_tex_coords: int) -> Tuple[np.ndarray, np.ndarray]:
    bias = np.zeros((MAX_UVS, 2), dtype=np.float32)
    scale = np.zeros((MAX_UVS, 2), dtype=np.float32)
    for uv in range(num_tex_coords):
        base = np.float32(0.02 * uv + 0.01 * (representation_index % 5))
        span = np.float32(1.0 - 0.1 * uv)
        bias[uv][0] = base
        bias[uv][1] = base + np.float32(0.05)
        scale[uv][0] = span / np.float32(65535.0)
        scale[uv][1] = (span * np.float32(0.9)) / np.float32(65535.0)
    return bias, scale


def transform_points(transform: np.ndarray, points: np.ndarray) -> np.ndarray:
    matrix = np.asarray(transform, dtype=np.float64)
    pts = np.asarray(points, dtype=np.float64)
    return (pts @ matrix[:, :3].T + matrix[:, 3]).astype(np.float32)


def voxel_centers(spec: VoxelSpec) -> np.ndarray:
    rows = []
    for brick in spec.bricks:
        for offset in brick.ordered_offsets:
            rows.append(
                [
                    (brick.position[0] + offset[0] + 0.5) * spec.lod_error,
                    (brick.position[1] + offset[1] + 0.5) * spec.lod_error,
                    (brick.position[2] + offset[2] + 0.5) * spec.lod_error,
                ]
            )
    return np.asarray(rows, dtype=np.float32).reshape(-1, 3)


def try_compress(payload: bytes) -> Optional[bytes]:
    lz4_frame = _import_lz4_frame()
    if lz4_frame is None:
        return None
    return lz4_frame.compress(payload)


def _import_lz4_frame():
    try:
        import lz4.frame  # type: ignore

        return lz4.frame
    except ImportError:
        pass
    import sys

    for extra in _pydeps_candidates():
        if extra not in sys.path:
            sys.path.insert(0, extra)
        try:
            import lz4.frame  # type: ignore

            return lz4.frame
        except ImportError:
            sys.path.remove(extra)
    return None


def _pydeps_candidates() -> List[str]:
    here = os.path.abspath(__file__)
    path = os.path.dirname(here)
    out: List[str] = []
    for _ in range(8):
        out.append(os.path.join(path, "cache", "pydeps"))
        parent = os.path.dirname(path)
        if parent == path:
            break
        path = parent
    env = os.environ.get("ATREEVIEWER_PYDEPS")
    if env:
        out.insert(0, env)
    return out


def assets_dir(explicit: Optional[str] = None) -> str:
    """Local copy of the contract section 7 asset resolution rule.

    ``atreeviewer._deps.assets_dir`` is owned by dev1 and is preferred when it
    exists; this fallback keeps the fixture usable on its own branch.
    """
    if explicit:
        return explicit
    env = os.environ.get("ATREEVIEWER_ASSETS")
    if env:
        return env
    try:
        from atreeviewer import _deps  # type: ignore

        getter = getattr(_deps, "assets_dir", None)
        if callable(getter):
            return str(getter())
    except Exception:
        pass
    path = os.path.dirname(os.path.abspath(__file__))
    for _ in range(8):
        candidate = os.path.join(path, "assets", "yoshino_cherry_01")
        if os.path.isdir(candidate):
            return candidate.replace("\\", "/")
        parent = os.path.dirname(path)
        if parent == path:
            break
        path = parent
    return os.path.join(os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__)))), os.pardir, "assets", "yoshino_cherry_01").replace("\\", "/")


# -----------------------------------------------------------------------------
# independent read back
# -----------------------------------------------------------------------------


def read_back(path: str, tail_hint: int = 0, faults: Optional[Dict[str, object]] = None) -> Dict[str, object]:
    """Parse a container without numpy views of the contract dtypes.

    Returns the header, the array table and the payload split by byte range.
    Used to prove that the bytes on disk match the manifest the builder produced.
    Every header field is read through HEADER_FIELDS, the table the writer packs
    from, so this is a check of the payload and the array table rather than a
    second hand written copy of the offsets.

    Unlike the product reader this one reports bytes after the payload instead of
    refusing or silently ignoring them, because the fixture has to be able to
    verify the ``tail_bytes`` knob it just wrote. ``tail_hint`` is the byte count the
    manifest says the knob added; it is only needed for a compressed container,
    where the frame length is not derivable from payload_size.

    ``faults`` is ``manifest["faults"]`` of a fault asset, and it is only about the three
    knobs that make the header a lie about where the bytes are: a counts claim, a name blob
    claim, and a compressed flag on an unframed payload. Each describes a file whose own
    array table cannot be followed, so the layout is read from the clean table the writer
    recorded and the claim is returned beside it for ``verify_written`` to compare. Without
    that this parser refuses the very file it exists to prove the knob wrote.
    """
    declared = dict((faults or {}).get("declared") or {})
    clean_counts = dict((faults or {}).get("clean_counts") or {})
    with open(path, "rb") as handle:
        blob = handle.read()
    if len(blob) < HEADER_SIZE:
        raise AssertionError(
            "file %s is %d bytes, shorter than the %d byte v5 header" % (path, len(blob), HEADER_SIZE)
        )
    header = blob[:HEADER_SIZE]
    if header[0:4] != MAGIC:
        raise AssertionError("bad magic %r" % header[0:4])
    container_version = read_header_field(header, "container_version")[0]
    format_version = read_header_field(header, "format_version")[0]
    flags = read_header_field(header, "flags")[0]
    payload_size = read_header_field(header, "payload_size")[0]
    voxel_mask = read_header_field(header, "voxel_materials_mask")[0]
    num_rays = read_header_field(header, "num_rays")[0]
    ray_backup = read_header_field(header, "ray_backup")[0]
    separable = read_header_field(header, "separable")[0]
    voxel_ndf = read_header_field(header, "voxel_ndf")[0]
    voxel_opacity = read_header_field(header, "voxel_opacity")[0]
    normal_precision = read_header_field(header, "normal_precision")[0]
    normal_bits = read_header_field(header, "normal_bits")[0]
    uv_bits = read_header_field(header, "uv_bits")[0]
    num_tex_coords = read_header_field(header, "num_tex_coords")[0]
    has_tangents = read_header_field(header, "has_tangents")[0] != 0
    has_vertex_colors = read_header_field(header, "has_vertex_colors")[0] != 0
    bounds_min = read_header_field(header, "mesh_bounds_min")
    bounds_max = read_header_field(header, "mesh_bounds_max")
    sphere = read_header_field(header, "mesh_sphere")
    num_materials = read_header_field(header, "num_materials")[0]
    counts = read_header_field(header, "counts")
    if container_version != CONTAINER_VERSION:
        raise AssertionError("container version %d, expected %d" % (container_version, CONTAINER_VERSION))
    if format_version != FORMAT_VERSION:
        raise AssertionError(
            "this writer only produces format %d, the file says %d" % (FORMAT_VERSION, format_version)
        )
    # The array table as the file states it, and as the bytes require it. A counts claim or a
    # name blob claim moves the first against the second, which is the defect; following the
    # claim would stop this parser before it can read anything, so the layout comes from the
    # clean table the writer recorded and the claim stays published for the check.
    claimed_counts = [int(c) for c in counts]
    layout_counts = claimed_counts
    if declared.get("counts_extra_bytes") or declared.get("name_blob_claims_too_large"):
        if not clean_counts:
            raise AssertionError("a header claim knob is declared with no clean_counts evidence")
        layout_counts = [int(clean_counts[name]) for name in ARRAY_NAMES]
    expected_payload = sum(c * e for c, e in zip(layout_counts, ELEMENT_SIZES))
    if expected_payload != payload_size:
        raise AssertionError(
            "array table needs %d bytes, header says %d%s"
            % (expected_payload, payload_size, "" if layout_counts == claimed_counts
               else " (the header claims %s, which is the declared defect)" % claimed_counts)
        )
    on_disk = blob[HEADER_SIZE:]
    trailing = 0
    tail_window = on_disk
    unreadable = None
    if declared.get("frame_truncated_bytes"):
        # The frame is short by the knob, so nothing after the header decodes and there is no
        # array table to walk. The header still says what the file claims, and that claim plus
        # the recorded cut is the whole of the defect, so the check reads the header and stops.
        unreadable = "frame truncated by %d bytes" % int(declared["frame_truncated_bytes"])
    if tail_hint:
        tail_window = on_disk[: len(on_disk) - int(tail_hint)]
    if unreadable is not None:
        # Nothing after the header decodes: the frame is short by the knob, so there is no
        # payload to hand back. The header claim, the recorded cut and the file size are the
        # whole defect, and the array table above is arithmetic on counts, so it still says what
        # the file promised.
        raw = b""
        names_count = 0
    else:
        if flags & FLAG_COMPRESSED and not declared.get("compressed_flag_without_frame"):
            frame = _import_lz4_frame()
            if frame is None:
                raise AssertionError("lz4 is required to read a compressed container")
            try:
                raw = frame.decompress(tail_window)
                trailing = int(tail_hint) if tail_hint else 0
            except Exception:
                # A frame reader should stop at the end mark; some builds raise on the
                # bytes after it. Trim from the end until the frame reads cleanly, which
                # is the tail a knob wrote, counted.
                raw = None
                for cut in range(1, min(len(on_disk), 4096) + 1):
                    try:
                        raw = frame.decompress(on_disk[: len(on_disk) - cut])
                    except Exception:
                        continue
                    trailing = cut
                    break
                if raw is None:
                    raise AssertionError(
                        "payload frame does not decompress, %d bytes after the header" % len(on_disk)
                    )
        else:
            if len(on_disk) < payload_size:
                raise AssertionError(
                    "only %d bytes after the header, header promises %d" % (len(on_disk), payload_size)
                )
            # Bytes past payload_size are the tail, not part of the payload.
            trailing = len(on_disk) - payload_size
            raw = on_disk[:payload_size]
        if len(raw) != payload_size:
            raise AssertionError("payload is %d bytes, header promises %d" % (len(raw), payload_size))
        # The name blob is sized by the clean count, so a header that claims more names than the
        # blob holds is read at its real length and the claim is compared, not followed.
        names_count = int(num_materials)
        if declared.get("num_materials_extra"):
            names_count = int((faults or {}).get("num_materials_clean", num_materials))
    # The array table is arithmetic on the counts the header carries, so it is stated even when
    # the bytes under it are not: a check of a truncated frame still has to be able to name the
    # layout the file promised.
    ranges: Dict[str, Tuple[int, int]] = {}
    cursor = 0
    for slot in range(ARRAY_COUNT):
        ranges[array_name(slot)] = (cursor, int(layout_counts[slot]) * int(ELEMENT_SIZES[slot]))
        cursor += int(layout_counts[slot]) * int(ELEMENT_SIZES[slot])
    names_start, names_length = ranges[array_name(SLOT_MATERIAL_NAMES)]
    return {
        "magic": header[0:4].decode("ascii"),
        "header_size": HEADER_SIZE,
        "container_version": container_version,
        "format_version": format_version,
        "flags": flags,
        "payload_size": payload_size,
        "voxel_materials_mask": voxel_mask,
        "num_rays": num_rays,
        "ray_backup": ray_backup,
        "separable": separable,
        "voxel_ndf": voxel_ndf,
        "voxel_opacity": voxel_opacity,
        "normal_precision": normal_precision,
        "normal_bits": normal_bits,
        "uv_bits": uv_bits,
        "num_tex_coords": num_tex_coords,
        "has_tangents": has_tangents,
        "has_vertex_colors": has_vertex_colors,
        "bounds_min": bounds_min,
        "bounds_max": bounds_max,
        "lod_sphere": sphere,
        "num_materials": num_materials,
        "material_names": unpack_material_names(raw[names_start : names_start + names_length], names_count),
        # What the blob on disk actually holds, as against what the header claims: the two
        # differ exactly when the num_materials knob is on, and a check that compares the
        # claim to the builder's list needs both numbers to say which one is the defect. None
        # when nothing after the header decodes at all, because then the blob holds nothing
        # a reader can count.
        "num_materials_in_blob": (None if unreadable is not None else names_count),
        "claimed_counts": dict(zip(ARRAY_NAMES, claimed_counts)),
        "counts": dict(zip(ARRAY_NAMES, [int(c) for c in counts])),
        "ranges": ranges,
        "payload": raw,
        # Set when the frame itself is the defect: the file is short, so the payload the header
        # promises is not there to walk. A check of array bytes has to skip, a check of the
        # header claim and the recorded cut must not.
        "payload_unreadable": unreadable,
        # Byte facts the product reader does not report: bytes the container never
        # claimed, and the flag bits the format never defined.
        "file_size": len(blob),
        "payload_on_disk": len(on_disk) - trailing,
        "trailing_bytes": trailing,
        "tail_file_offset": (HEADER_SIZE + len(on_disk) - trailing) if trailing else None,
        "tail_hex": on_disk[len(on_disk) - trailing :][:16].hex() if trailing else "",
        "unknown_flag_bits": int(flags) & ~FLAG_COMPRESSED,
        "header_hex": bytes(header).hex(),
    }


#: The slots this module can put a dtype on, by its own dtype constant. The mesh and voxel
#: payload arrays are raw per-attribute bytes, so they are not here: a layout question is
#: answered from the tables, not from the vertex data.
TABLE_DTYPES = {
    SLOT_NODES: NODE_DTYPE,
    SLOT_REPRESENTATIONS: REPRESENTATION_DTYPE,
    SLOT_INSTANCES: INSTANCE_DTYPE,
    SLOT_MATERIAL_RANGES: MATERIAL_RANGE_DTYPE,
    SLOT_DECODE_INFOS: DECODE_INFO_DTYPE,
    SLOT_BRICKS: BRICK_DTYPE,
    SLOT_VOXEL_REPRESENTATION_INDICES: np.dtype(np.uint32),
}


def asset_tables(path: str) -> Dict[str, np.ndarray]:
    """The shipped asset's own tables, unpacked by this module and nothing else.

    ``read_back`` already returns the decoded payload and the array byte ranges, so this only
    puts the published dtype on each range. It is the measurement half of ``asset_layout`` and it is
    useful on its own: a test that wants the real node rows does not have to re-derive the slot
    numbers, and none of it goes through ``atreeviewer.core``, so the fixture stays a second
    opinion rather than a mirror of the reader under test.

    The returned keys are the published array names, plus ``_format_version``, ``_flags`` and
    ``_payload_size`` as one element arrays.
    """
    parsed = read_back(path)
    if parsed["payload_unreadable"] is not None:
        raise AssertionError("the payload of %s does not decode: %s" % (path, parsed["payload_unreadable"]))
    payload = parsed["payload"]
    out = {}
    for slot, dtype in TABLE_DTYPES.items():
        name = ARRAY_NAMES[slot]
        start, size = parsed["ranges"][name]
        out[name] = np.frombuffer(payload[start : start + size], dtype=dtype)
    out["_format_version"] = np.array([parsed["format_version"]], dtype=np.uint32)
    out["_flags"] = np.array([parsed["flags"]], dtype=np.uint32)
    out["_payload_size"] = np.array([len(payload)], dtype=np.uint64)
    return out


def asset_layout(path: str) -> Dict[str, object]:
    # type: (str) -> Dict[str, object]
    """A shipped v5 asset measured into the same vocabulary the bake writer plans in.

    The bake groups representations by archetype: one mesh row, one ladder run shared by every
    leaf of that archetype, and the internal (assembly) rows after the whole ladder block. This
    walks the node table, groups the leaves by the exact (mesh row, span) pair they name, and
    reports the layout in the terms ``plan_bake_layout`` produces, so a plan can be compared to
    bytes rather than asserted from memory.

    Returns the counts, ``mesh_rows``, ``ladders``, ``leaves``, ``ladder_rows`` (one row list per
    archetype, in first-leaf order), the first internal row, the proxy ids, and the ladder-order
    census: ``tied_archetypes``/``tied_nodes`` (spans with an equal ``lod_error`` run),
    ``voxel_rule_split_nodes`` (spans where the value answer and the stored-position answer pick
    different voxel rows), ``descending_spans``, ``empty_spans`` and ``mesh_in_span``. Every one
    of these is derived from the arrays, so an asset re-baked with different content changes the
    answer, which is the point of measuring instead of quoting.
    """
    tables = asset_tables(path)
    nodes = tables[ARRAY_NAMES[SLOT_NODES]]
    reps = tables[ARRAY_NAMES[SLOT_REPRESENTATIONS]]
    indices = tables[ARRAY_NAMES[SLOT_VOXEL_REPRESENTATION_INDICES]]
    rep_total = int(len(reps))

    def error_of(row):
        return None if not 0 <= row < rep_total else float(reps[row]["lod_error"])

    def is_voxel_of(row):
        return None if not 0 <= row < rep_total else int(reps[row]["type"]) == REPRESENTATION_TYPE_VOXEL

    voxel_rows = [int(i) for i in range(rep_total) if int(reps[i]["type"]) == REPRESENTATION_TYPE_VOXEL]
    mesh_row_ids = [int(i) for i in range(rep_total) if int(reps[i]["type"]) == REPRESENTATION_TYPE_MESH]
    leaves: Dict[Tuple[int, Tuple[int, ...]], Dict[str, object]] = {}
    order = []  # type: List[Tuple[int, Tuple[int, ...]]]
    internal_reached = set()  # type: set
    # The claim census, kept separate from ``internal_reached`` on purpose. ``container.validate_tree``
    # stage 6 refuses a row that a leaf and an internal node both reach, because the leaf places it
    # with its instance transform and the internal node places it in assembly space. The purified set
    # below subtracts the ladder rows from the internal rows to describe the proxy block, so it cannot
    # answer that question: it is empty of conflicts by construction. These two hold every claim as
    # the node table states it, and ``claim_conflicts`` is the stage 6 candidate list.
    leaf_claims = set()  # type: set
    internal_claims = set()  # type: set
    entry_out_of_range = []  # type: List[Tuple[int, int]]
    marker_entries = []  # type: List[Tuple[int, int]]
    descending = []  # type: List[int]
    empty_spans = []  # type: List[int]
    mesh_in_span = []  # type: List[int]
    for index in range(int(len(nodes))):
        row = nodes[index]
        start = int(row["voxel_index_offset"])
        length = int(row["voxel_index_count"])
        span = [int(v) for v in indices[start : start + length].tolist()]
        leaf = int(row["child0"]) == int(K_INVALID_INDEX)
        for entry in span:
            if entry >= rep_total:
                entry_out_of_range.append((index, entry))
                if entry == int(K_INVALID_INDEX):
                    marker_entries.append((index, entry))
                continue
            (leaf_claims if leaf else internal_claims).add(entry)
        if not leaf:
            internal_reached.update(span)
            facts = chain_facts(span, error_of, is_voxel_of)
            if facts["descending_pairs"]:
                descending.append(index)
            if not span:
                empty_spans.append(index)
            if facts["mesh_rows"]:
                mesh_in_span.append(index)
            continue
        mesh = int(row[NODE_MESH_FIELD])
        if 0 <= mesh < rep_total:
            leaf_claims.add(mesh)
        key = (mesh, tuple(span))
        if key not in leaves:
            facts = chain_facts(span, error_of, is_voxel_of)
            # docs/CONTRACT.md 10.79: a leaf's reply list is its voxel chain with the mesh row
            # appended after every level. The appended row carries the mesh error, which a bake
            # stores as 0.0, so a span that is itself stored fine to coarse still ends on one
            # fall. This is the list a reader is asked to produce, measured here from the table
            # rather than from the builder that wrote the file.
            reply_list = list(span) + ([mesh] if 0 <= mesh < rep_total else [])
            reply_errors = [error_of(entry) for entry in reply_list]
            reply_falls = [
                [p, reply_list[p + 1]]
                for p, (a, b) in enumerate(zip(reply_errors, reply_errors[1:]))
                if a is not None and b is not None and b < a
            ]
            leaves[key] = {
                "mesh_row": mesh,
                "span": list(span),
                "leaf_nodes": [],
                "lod_errors": list(facts["lod_errors"]),
                "kinds": list(facts["kinds"]),
                "tie_groups": list(facts["tie_groups"]),
                "monotonic": facts["monotonic"],
                "descending_pairs": list(facts["descending_pairs"]),
                "ends_agree": facts["ends_agree"],
                "voxel_rule_split": facts["voxel_rule_split"],
                "finest_by_value": facts["finest_voxel_by_value"],
                "coarsest_by_value": facts["coarsest_voxel_by_value"],
                "coarsest_voxel_by_position": facts["coarsest_voxel_by_position"],
                # docs/CONTRACT.md 10.79: a leaf's reply list is its voxel chain with the mesh
                # row appended after every level. The mesh row carries no lod_error of the ladder,
                # so appending it ends the list at 0.0 and the list "falls" there whatever the
                # span does. This is the reply list a reader is asked to produce, measured here
                # from the table rather than from the builder that wrote it.
                "reply_list": reply_list,
                "reply_list_errors": [None if v is None else float(v) for v in reply_errors],
                "reply_list_descends_at": [list(v) for v in reply_falls],
                "reply_list_monotonic": not reply_falls,
                # ``reply_list_descends_at`` records the position of the entry the sequence drops
                # *from*, so a list that falls on the appended mesh row reports len(span) - 1.
                "reply_list_falls_at_mesh_only": (
                    len(reply_falls) == 1
                    and bool(span)
                    and reply_falls[0][0] == len(span) - 1
                    and 0 <= mesh < rep_total
                ),
                # Which end of the index order the mesh row lands on. Sorting the reply list by
                # row is what the stored span order does, so this is the lane the file shows a
                # reader that answers in stored order rather than contract order.
                "reply_list_mesh_last_by_index": (
                    bool(span)
                    and 0 <= mesh < rep_total
                    and mesh > max(span)
                ),
            }
            order.append(key)
        leaves[key]["leaf_nodes"].append(index)
    archetypes = [leaves[key] for key in order]
    for record in archetypes:
        internal_reached.difference_update(record["span"])
        internal_reached.discard(record["mesh_row"])
    ladder_block = sorted({row for record in archetypes for row in record["span"]} | {r["mesh_row"] for r in archetypes})
    return {
        "path": path.replace("\\", "/"),
        "format_version": int(tables["_format_version"][0]),
        "flags": int(tables["_flags"][0]),
        "counts": {
            "nodes": int(len(nodes)),
            "representations": rep_total,
            "voxel_representation_indices": int(len(indices)),
            "instances": int(len(tables["instances"])),
            "voxel_rows": len(voxel_rows),
            "mesh_rows": len(mesh_row_ids),
        },
        "mesh_rows": mesh_row_ids,
        "ladders": [len(record["span"]) for record in archetypes],
        "leaves": [len(record["leaf_nodes"]) for record in archetypes],
        "ladder_rows": [list(record["span"]) for record in archetypes],
        "archetype_mesh_rows": [record["mesh_row"] for record in archetypes],
        "archetypes": archetypes,
        "leaf_nodes": sum(len(record["leaf_nodes"]) for record in archetypes),
        "internal_nodes": int(len(nodes)) - sum(len(record["leaf_nodes"]) for record in archetypes),
        "internal_first_row": (min(sorted(internal_reached)) if internal_reached else None),
        "internal_rows": sorted(internal_reached),
        # The stage 6 census, stated as the node table states it: every row a leaf reaches (its
        # mesh row plus its span) against every row an internal node's span reaches. A bake keeps
        # these disjoint because the proxy block starts after the ladder block, so an empty
        # ``claim_conflicts`` is the evidence that the shipped layout gives a row one space, and a
        # non empty one is a shape the container now refuses on load rather than a lazy model answer.
        "leaf_claim_rows": sorted(leaf_claims),
        "internal_claim_rows": sorted(internal_claims),
        "claim_conflicts": sorted(leaf_claims & internal_claims),
        "span_entries_out_of_range": entry_out_of_range,
        "span_marker_entries": marker_entries,
        "ladder_block_range": [ladder_block[0], ladder_block[-1]] if ladder_block else None,
        "ladder_rows_contiguous": bool(ladder_block) and ladder_block == list(
            range(ladder_block[0], ladder_block[0] + len(ladder_block))
        ),
        "tied_archetypes": [i for i, r in enumerate(archetypes) if r["tie_groups"]],
        "tied_nodes": sum(len(r["leaf_nodes"]) for r in archetypes if r["tie_groups"]),
        # Item 5, counted over leaf nodes that have a span. ``reply_lists`` is how many leaves
        # have a ladder at all, ``monotonic_reply_lists`` the ones whose reply list (the span
        # with the mesh row appended, per docs/CONTRACT.md 10.79) reads fine to coarse all the way
        # through, and ``reply_lists_mesh_tail`` the ones that fall only at that appended mesh row
        # -- the honest reading of a shipped bake, where the ladder is ordered and the mesh row's
        # 0.0 error is what breaks the sequence. ``tests/fixtures/synth_assets.write_bake_asset``
        # publishes the same names for a fixture, so a test can compare the two.
        "reply_lists": sum(
            len(r["leaf_nodes"]) for r in archetypes if r["span"]
        ),
        "monotonic_reply_lists": sum(
            len(r["leaf_nodes"]) for r in archetypes if r["span"] and r["reply_list_monotonic"]
        ),
        "nonmonotonic_reply_lists": sum(
            len(r["leaf_nodes"])
            for r in archetypes
            if r["span"] and not r["reply_list_monotonic"]
        ),
        "reply_lists_mesh_tail": sum(
            len(r["leaf_nodes"]) for r in archetypes if r["reply_list_falls_at_mesh_only"]
        ),
        "reply_lists_mesh_last_by_index": sum(
            len(r["leaf_nodes"]) for r in archetypes if r["reply_list_mesh_last_by_index"]
        ),
        "reply_list_samples": [
            {
                "archetype": i,
                "mesh_row": r["mesh_row"],
                "span": list(r["span"]),
                "list": list(r["reply_list"]),
                "errors": [None if v is None else float(v) for v in r["reply_list_errors"]],
                "descends_at": [list(v) for v in r["reply_list_descends_at"]],
                "monotonic": r["reply_list_monotonic"],
                "mesh_tail": r["reply_list_falls_at_mesh_only"],
                "mesh_last_by_index": r["reply_list_mesh_last_by_index"],
                "leaf_nodes": len(r["leaf_nodes"]),
            }
            for i, r in enumerate(archetypes)
            if r["span"]
        ],
        "voxel_rule_split_nodes": sum(len(r["leaf_nodes"]) for r in archetypes if r["voxel_rule_split"]),
        "descending_spans": descending,
        "empty_spans": empty_spans,
        "mesh_in_span": mesh_in_span,
        "unreferenced_rows": [
            row for row in range(rep_total)
            if row not in set(ladder_block) and row not in internal_reached
        ],
    }


# -----------------------------------------------------------------------------
# the read side: attribute rows and material ranges, decoded from the bytes
# -----------------------------------------------------------------------------


def octahedron_decode_xy_bulk(ix, iy, bits: int = NORMAL_BITS) -> np.ndarray:
    # type: (np.ndarray, np.ndarray, int) -> np.ndarray
    """``octahedron_decode_xy`` over two columns, in the scalar function's arithmetic order.

    Same formulas as ``docs/FORMAT.md`` 5 gives for ``octahedronDecode``, with the same cast
    points: the octahedral diamond is unfolded in float64, the three components are joined as
    float32, and the normalisation divides by the float32 length. A reader that folds the
    cast order gets answers a ulp apart from this one, which is why the cast points are
    written here rather than left to whatever dtype numpy picks.
    """
    qmax = float((1 << int(bits)) - 1)
    x = np.asarray(ix, dtype=np.float64).reshape(-1)
    y = np.asarray(iy, dtype=np.float64).reshape(-1)
    if x.shape != y.shape:
        raise ValueError("octahedral columns are %s and %s" % (x.shape, y.shape))
    fx = x * (2.0 / qmax) - 1.0
    fy = y * (2.0 / qmax) - 1.0
    fz = 1.0 - np.abs(fx) - np.abs(fy)
    t = np.clip(-fz, 0.0, 1.0)
    fx = fx + np.where(fx >= 0.0, -t, t)
    fy = fy + np.where(fy >= 0.0, -t, t)
    out = np.stack([fx, fy, fz], axis=1).astype(np.float32)
    squares = out * out
    length = np.sqrt(squares[:, 0] + squares[:, 1] + squares[:, 2])
    nonzero = length > np.float32(0.0)
    out[nonzero] = out[nonzero] / length[nonzero].reshape(-1, 1)
    return out


def decode_attribute_rows(
    block, stride, has_tangents=False, has_vertex_colors=False, num_tex_coords=1,
    kind="mesh", voxel_ndf=0, voxel_opacity=0, uv_scale=None, uv_bias=None,
    normal_bits: int = NORMAL_BITS,
):
    # type: (np.ndarray, int, bool, bool, int, str, int, int, Optional[np.ndarray], Optional[np.ndarray], int) -> Dict[str, object]
    """One attribute block, read the way the format says to read it.

    ``block`` is a ``(records, stride)`` uint8 array, or a flat byte array of exactly
    ``records * stride`` bytes. The lane order is ``appendNormal``, ``appendTangent``,
    ``appendColor``, ``appendUVs`` from ``Encode/AssemblyTreeEncode.cpp`` 114-154 as
    ``docs/FORMAT.md`` 5 restates it: four normal bytes, then the tangent only when the header
    says so, then the color, whose slot is present whether or not ``has_vertex_colors`` is on
    (the builder forces it on for a voxel row), then ``num_tex_coords`` pairs of u16.

    The answer holds both readings of every lane: the raw bytes as the file carries them and
    the decoded values, so a test can compare the reader's output against either without
    re-deriving the lane arithmetic. ``kind="voxel"`` is what makes the color lane mean
    something else: with ``voxel_ndf`` the A byte is the NDF anisotropy and with
    ``voxel_opacity`` the B byte is the coverage, per the header comment at
    ``AssemblyTreeResources.h`` 218-221, which ``docs/FORMAT.md`` 5.0 records as a claim no
    checked-in upstream writer produces. This fixture produces it on purpose, because the
    only way to see what a reader does with that byte is to write one.
    """
    stride = int(stride)
    if stride <= 0:
        raise ValueError("attribute stride must be positive, got %d" % stride)
    arr = np.asarray(block)
    if arr.dtype != np.uint8:
        arr = arr.view(np.uint8)
    arr = arr.reshape(-1)
    if arr.size % stride:
        raise ValueError(
            "attribute block is %d bytes, which is not a whole number of %d byte records"
            % (arr.size, stride)
        )
    rows = arr.reshape(-1, stride)
    total = int(len(rows))
    column = 0
    out = {"records": total, "stride": stride, "kind": kind}
    if stride < NORMAL_BYTES:
        raise ValueError("attribute stride %d cannot hold a normal" % stride)
    normal_bytes = rows[:, column : column + NORMAL_BYTES].copy()
    out["normal_bytes"] = normal_bytes
    out["normals"] = octahedron_decode_xy_bulk(
        normal_bytes[:, 0], normal_bytes[:, 1], normal_bits
    )
    column += NORMAL_BYTES
    out["tangent_bytes"] = None
    out["tangents"] = None
    out["tangent_parity"] = None
    if has_tangents:
        if stride < column + TANGENT_BYTES:
            raise ValueError("attribute stride %d cannot hold a tangent after the normal" % stride)
        tan = rows[:, column : column + TANGENT_BYTES].copy()
        out["tangent_bytes"] = tan
        out["tangents"] = octahedron_decode_xy_bulk(tan[:, 0], tan[:, 1], normal_bits)
        out["tangent_parity"] = tan[:, 2].copy()
        column += TANGENT_BYTES
    if stride < column + COLOR_BYTES:
        raise ValueError("attribute stride %d cannot hold a color after the fields above" % stride)
    color_bytes = rows[:, column : column + COLOR_BYTES].copy()
    out["color_bytes"] = color_bytes
    out["colors"] = color_bytes.astype(np.float32) / np.float32(255.0)
    out["ndf_anisotropy"] = color_bytes[:, 3].copy() if (kind == "voxel" and int(voxel_ndf)) else None
    out["coverage"] = color_bytes[:, 2].copy() if (kind == "voxel" and int(voxel_opacity)) else None
    out["color_is_data"] = bool(kind == "voxel" or has_vertex_colors)
    column += COLOR_BYTES
    uvs = []  # type: List[np.ndarray]
    uv_bytes = []  # type: List[np.ndarray]
    for uv_index in range(int(num_tex_coords)):
        if stride < column + UV_BYTES:
            raise ValueError(
                "attribute stride %d runs out before uv set %d, which needs bytes %d..%d"
                % (stride, uv_index, column, column + UV_BYTES)
            )
        pair = rows[:, column : column + UV_BYTES].copy()
        q = pair[:, 0].astype(np.uint16) | (pair[:, 1].astype(np.uint16) << np.uint16(8))
        r = pair[:, 2].astype(np.uint16) | (pair[:, 3].astype(np.uint16) << np.uint16(8))
        uv_bytes.append(np.stack([q, r], axis=1))
        if uv_scale is None or uv_bias is None:
            uvs.append(None)
        else:
            scale = np.asarray(uv_scale, dtype=np.float32).reshape(-1)
            bias = np.asarray(uv_bias, dtype=np.float32).reshape(-1)
            uvs.append(
                (bias[:2].astype(np.float64)
                 + uv_bytes[-1].astype(np.float64) * scale[:2].astype(np.float64)).astype(np.float32)
            )
        column += UV_BYTES
    out["uv_bytes"] = uv_bytes
    out["uv_sets"] = uvs
    out["lane_end"] = column
    if column != stride:
        raise ValueError(
            "the fields of a stride %d record end at byte %d, so %d bytes of the record are "
            "not addressed by has_tangents=%s and num_tex_coords=%s"
            % (stride, column, stride - column, has_tangents, num_tex_coords)
        )
    return out


def attribute_lane_order(
    has_tangents=False, has_vertex_colors=False, num_tex_coords=1, kind="mesh"
):
    # type: (bool, bool, int, str) -> Tuple[Tuple[str, int], ...]
    """The byte lanes of one record, in order, with the width of each.

    The one place the lane arithmetic is stated, so the writer's packing loop, this table and
    ``decode_attribute_rows`` cannot disagree about where the color starts. A mesh row with
    ``has_vertex_colors`` off still carries the four color bytes: the slot is unconditional in
    v5, which is the whole reason a voxel row can hold baked shading in an asset whose header
    says it has no vertex colors (``docs/FORMAT.md`` 5.0).
    """
    lanes = [("normal", NORMAL_BYTES)]
    if has_tangents:
        lanes.append(("tangent", TANGENT_BYTES))
    lanes.append(("color", COLOR_BYTES))
    for uv_index in range(int(num_tex_coords)):
        lanes.append(("uv%d" % uv_index, UV_BYTES))
    return tuple(lanes)


def attribute_stream_expectation(
    first_record, records, representation_index, kind="mesh", has_tangents=False,
    has_vertex_colors=False, num_tex_coords=1, voxel_ndf=0, voxel_opacity=0,
    uv_scale=None, uv_bias=None,
):
    # type: (int, int, int, str, bool, bool, int, int, int, Optional[np.ndarray], Optional[np.ndarray]) -> Dict[str, object]
    """The attribute rows a writer of this module intends, computed without touching a file.

    ``AtreeBuilder`` fills the stream from the record's own index in it, through
    ``_unit_vector_bulk`` and ``_mix_bulk``, so the intended values are a function of four
    numbers: the index of the first record, how many there are, which representation owns them,
    and the header flags. That is what this recomputes. It is the third opinion on the same
    bytes: the writer's encode, this intent, and the product reader's decode, and a round trip
    that only agrees with the writer because both forgot to encode a lane is caught by the
    intent side, which never looks at the block.

    ``raw`` in the answer is the byte block the intent corresponds to, built with the same
    packing the writer uses, so a test can compare it to the file's bytes lane by lane. The
    decoded lanes come from ``decode_attribute_rows`` on those bytes, so intent and read side
    of this module are held to the same answer the product has to produce.
    """
    header = {
        "has_tangents": bool(has_tangents),
        "has_vertex_colors": bool(has_vertex_colors),
        "num_tex_coords": int(num_tex_coords),
    }
    stride = sum(width for _name, width in attribute_lane_order(kind=kind, **header))
    total = int(records)
    rec = np.arange(int(first_record), int(first_record) + total, dtype=np.int64)
    rep = int(representation_index)
    block = np.zeros((total, stride), dtype=np.uint8) if total else np.zeros((0, stride), np.uint8)
    if uv_scale is None or uv_bias is None:
        bias, scale = _decode_info_for(rep, int(num_tex_coords))
    else:
        bias = np.asarray(uv_bias, dtype=np.float32).reshape(MAX_UVS, 2)
        scale = np.asarray(uv_scale, dtype=np.float32).reshape(MAX_UVS, 2)
    if total:
        block[:, 0:2] = octahedron_encode_bulk(_unit_vector_bulk(rec + 7 * rep, 11))
        column = NORMAL_BYTES
        if header["has_tangents"]:
            block[:, column : column + 2] = octahedron_encode_bulk(
                _unit_vector_bulk(rec + 13 * rep, 23)
            )
            block[:, column + 2] = np.where((rec % 2) == 0, 0xFF, 0x00).astype(np.uint8)
            column += TANGENT_BYTES
        block[:, column : column + COLOR_BYTES] = 255
        if kind == "voxel":
            if int(voxel_ndf):
                block[:, column + 3] = (128.0 + _mix_bulk(rec, 43) * 127.0).astype(np.uint8)
            if int(voxel_opacity):
                block[:, column + 2] = (128.0 + _mix_bulk(rec, 47) * 127.0).astype(np.uint8)
        elif header["has_vertex_colors"]:
            block[:, column + 0] = (_mix_bulk(rec, 31) * 255.0).astype(np.uint8)
            block[:, column + 1] = (_mix_bulk(rec, 37) * 255.0).astype(np.uint8)
            block[:, column + 2] = (_mix_bulk(rec, 41) * 255.0).astype(np.uint8)
            block[:, column + 3] = (128.0 + _mix_bulk(rec, 43) * 127.0).astype(np.uint8)
        column += COLOR_BYTES
        for uv_index in range(int(num_tex_coords)):
            for comp in range(2):
                values = _mix_bulk(rec * 8 + uv_index * 2 + comp, 53 + rep)
                q = quantize_uv_bulk(
                    values, float(bias[uv_index][comp]), float(scale[uv_index][comp])
                )
                block[:, column] = (q & 0xFF).astype(np.uint8)
                block[:, column + 1] = ((q >> 8) & 0xFF).astype(np.uint8)
                column += 2
    decoded = decode_attribute_rows(
        block, stride, kind=kind, voxel_ndf=voxel_ndf, voxel_opacity=voxel_opacity,
        uv_scale=scale, uv_bias=bias, **header
    )
    decoded["raw"] = block
    decoded["vectors"] = (
        _unit_vector_bulk(rec + 7 * rep, 11) if total else np.zeros((0, 3))
    )
    decoded["tangent_vectors"] = (
        _unit_vector_bulk(rec + 13 * rep, 23) if total and header["has_tangents"] else None
    )
    return decoded


def unpack_brick_words_bulk(words):
    # type: (np.ndarray) -> Dict[str, np.ndarray]
    """``unpack_brick_words`` over an (n, 5) word array, in bulk.

    The bit reverse of the two mask words, the 19 bit signed position triple and the
    two bit blockMax are the same arithmetic as the scalar function, done as arrays, because a
    shipped bake carries 180974 bricks of them and a Python loop over that does not fit the
    selftest budget.
    """
    block = np.ascontiguousarray(words, dtype=np.uint32).reshape(-1, 5)
    mask_high = bitreverse32_bulk(block[:, 0]).astype(np.uint64)
    mask_low = bitreverse32_bulk(block[:, 1]).astype(np.uint64)
    mask = (mask_high << np.uint64(32)) | mask_low
    low = block[:, 2].astype(np.uint64)
    high = block[:, 3].astype(np.uint64)
    raw = np.stack(
        [
            (low >> np.uint64(6)) & np.uint64(POSITION_MASK),
            ((low >> np.uint64(25)) | (high << np.uint64(7))) & np.uint64(POSITION_MASK),
            (high >> np.uint64(12)) & np.uint64(POSITION_MASK),
        ],
        axis=1,
    )
    shifted = (raw << np.uint64(SIGN_SHIFT)) & np.uint64(0xFFFFFFFF)
    signed = (shifted.astype(np.int64) - 0x100000000 * (shifted >= np.uint64(0x80000000))).astype(np.int64)
    return {
        "mask": mask,
        "position": signed,
        "block_max": np.stack(
            [
                ((low & np.uint64(3)).astype(np.int64) + 1),
                (((low >> np.uint64(2)) & np.uint64(3)).astype(np.int64) + 1),
                (((low >> np.uint64(4)) & np.uint64(3)).astype(np.int64) + 1),
            ],
            axis=1,
        ),
        "vertex_offset": block[:, 4].astype(np.int64),
    }


def asset_material_stats(path: str) -> Dict[str, object]:
    # type: (str) -> Dict[str, object]
    """Every ``PackedMaterialRange`` row of a written asset, censused.

    The material range table is the only place the format says which element of a
    representation draws which material (``docs/FORMAT.md`` 4, ``PackedMaterialRange``), so the
    question a fixture has to answer is how many rows a representation carries, what the
    ``material_index`` values are, and whether any row is empty. This counts all of that from the
    bytes, per representation and for the file, in the shape ``write_bake_asset`` states its own
    law in, so the two are comparable.

    ``ranges_per_row`` is the histogram of ``num_material_ranges`` over all rows, split by kind.
    ``empty_ranges`` lists the range rows whose ``num_elements`` is zero, ``untiled_ranges`` the
    rows of one representation that do not abut in ``first_element`` order, and
    ``material_tuples`` the distinct ordered ``material_index`` sequences a row's ranges take.
    ``element_total`` is what every range's lengths sum to across the file, which is the number
    a reader needs to notice that a triangle or a brick is never left unclaimed.
    """
    tables = asset_tables(path)
    reps = tables[ARRAY_NAMES[SLOT_REPRESENTATIONS]]
    ranges = tables[ARRAY_NAMES[SLOT_MATERIAL_RANGES]]
    per_row = []  # type: List[Dict[str, object]]
    histogram = {}  # type: Dict[int, int]
    kind_histogram = {"mesh": {}, "voxel": {}}  # type: Dict[str, Dict[int, int]]
    empty_ranges = []  # type: List[Dict[str, object]]
    untiled = []  # type: List[Dict[str, object]]
    tuples = {}  # type: Dict[Tuple[int, ...], int]
    material_counts = {}  # type: Dict[int, int]
    breaks = []  # type: List[Dict[str, object]]
    element_total = 0
    for index in range(len(reps)):
        row = reps[index]
        first = int(row["first_material_range"])
        count = int(row["num_material_ranges"])
        kind = "voxel" if int(row["type"]) == REPRESENTATION_TYPE_VOXEL else "mesh"
        entries = ranges[first : first + count] if count else ranges[0:0]
        lengths = [int(v) for v in entries["num_elements"].tolist()]
        materials = tuple(int(v) for v in entries["material_index"].tolist())
        starts = [int(v) for v in entries["first_element"].tolist()]
        histogram[count] = histogram.get(count, 0) + 1
        kind_histogram[kind][count] = kind_histogram[kind].get(count, 0) + 1
        if count:
            tuples[materials] = tuples.get(materials, 0) + 1
        cursor = 0
        gap = None
        for position, (start, length) in enumerate(zip(starts, lengths)):
            if length == 0:
                empty_ranges.append({"representation": index, "kind": kind, "range": first + position})
            if gap is None and start != cursor:
                gap = position
            material = materials[position] if position < len(materials) else None
            if material is not None:
                material_counts[material] = material_counts.get(material, 0) + length
            cursor = max(cursor, start + length)
            element_total += length
        if gap is not None:
            untiled.append({"representation": index, "kind": kind, "first_gap": gap,
                            "starts": starts, "lengths": lengths})
        runs = _runs_from_elements([int(v) for v in materials]) if count else []
        if len(runs) != count:
            breaks.append(
                {
                    "representation": index,
                    "kind": kind,
                    "num_material_ranges": count,
                    "merged_runs": len(runs),
                    "materials": list(materials),
                }
            )
        per_row.append(
            {
                "representation": index,
                "kind": kind,
                "first_material_range": first,
                "num_material_ranges": count,
                "starts": starts,
                "lengths": lengths,
                "materials": list(materials),
                "elements": int(sum(lengths)),
            }
        )
    rows_with_ranges = sum(1 for r in per_row if r["num_material_ranges"])
    law = sorted(histogram)
    return {
        "path": path.replace("\\", "/"),
        "representations": len(reps),
        "mesh_rows": sum(1 for r in per_row if r["kind"] == "mesh"),
        "voxel_rows": sum(1 for r in per_row if r["kind"] == "voxel"),
        "range_rows": len(ranges),
        "ranges_used": sum(r["num_material_ranges"] for r in per_row),
        "ranges_per_row": histogram,
        "ranges_per_row_by_kind": kind_histogram,
        "range_counts": law,
        "rows": {count: sum(1 for r in per_row if r["num_material_ranges"] == count)
                 for count in law},
        "rows_by_kind": {
            kind: {count: sum(1 for r in per_row if r["kind"] == kind and r["num_material_ranges"] == count)
                   for count in sorted(kind_histogram[kind])}
            for kind in ("mesh", "voxel")
        },
        "rows_without_ranges": len(reps) - rows_with_ranges,
        "empty_ranges": empty_ranges,
        "untiled_ranges": untiled,
        "tiling_breaks": breaks,
        "material_tuples": {repr(k): v for k, v in sorted(tuples.items(), key=lambda kv: -kv[1])},
        "material_tuple_count": len(tuples),
        "material_histogram": dict(sorted(material_counts.items())),
        "element_total": element_total,
        "per_row": per_row,
    }


def asset_decode_stats(path: str, mask_histogram: bool = True) -> Dict[str, object]:
    # type: (str, bool) -> Dict[str, object]
    """The brick and attribute layout of a written asset, counted from its own bytes.

    This is the census that says which encoder branches a file actually exercises: how many
    voxel rows exist, how many of them hold nothing, how many carry a single material range,
    how the bricks' occupancy masks and blockMaxes distribute, and how many positions cross the
    19 bit sign boundary or the two word split of Y. The shipped bakes answer it once, and a
    synthetic asset answers it for the shapes the bakes do not hold, which is the reason this
    module writes files at all.

    ``mask_histogram`` is the count of bricks per occupied voxel number (1..64), so the value 64
    says a fully occupied mask was written and 1 says a lone one; ``sign_positions`` and
    ``split_positions`` count the two packed field edges. Pass ``mask_histogram=False`` to skip
    the bit counting on a file that only needs the row census.
    """
    tables = asset_tables(path)
    reps = tables[ARRAY_NAMES[SLOT_REPRESENTATIONS]]
    bricks = tables[ARRAY_NAMES[SLOT_BRICKS]]
    words = brick_records_to_words(bricks)
    decoded = unpack_brick_words_bulk(words)
    counts = popcount_bulk(decoded["mask"]) if mask_histogram else None
    positions = decoded["position"]
    block_max = decoded["block_max"]
    voxel_rows = [i for i in range(len(reps)) if int(reps[i]["type"]) == REPRESENTATION_TYPE_VOXEL]
    mesh_rows = [i for i in range(len(reps)) if int(reps[i]["type"]) == REPRESENTATION_TYPE_MESH]
    empty_rows = [i for i in voxel_rows if int(reps[i]["num_voxels"]) == 0]
    single_range = [i for i in voxel_rows if int(reps[i]["num_material_ranges"]) == 1]
    no_range = [i for i in voxel_rows if int(reps[i]["num_material_ranges"]) == 0]
    strides = sorted({int(reps[i]["attribute_stride"]) for i in range(len(reps))})
    # The furthest byte any representation's records reach, in stream coordinates: a file whose
    # rows leave a tail of the stream unaddressed is a file where a record was written and no
    # row claims it, and a file that reads past its own count is refused by the reader.
    reach = max(
        [
            int(reps[i]["attribute_offset"])
            + int(reps[i]["attribute_stride"])
            * (
                int(reps[i]["num_voxels"])
                if int(reps[i]["type"]) == REPRESENTATION_TYPE_VOXEL
                else int(reps[i]["num_verts"])
            )
            for i in range(len(reps))
        ],
        default=0,
    )
    stats = {
        "path": path.replace("\\", "/"),
        "representations": len(reps),
        "mesh_rows": len(mesh_rows),
        "voxel_rows": len(voxel_rows),
        "bricks": len(bricks),
        "voxel_elements": int(sum(int(reps[i]["num_voxels"]) for i in voxel_rows)),
        "empty_voxel_rows": empty_rows,
        "single_range_voxel_rows": single_range,
        "no_range_voxel_rows": no_range,
        "attribute_strides": strides,
        "attribute_reach": int(reach),
        "lone_voxel_bricks": int((counts == 1).sum()) if counts is not None else None,
        "full_bricks": int((counts == VOXELS_PER_BRICK).sum()) if counts is not None else None,
        "mask_histogram": (
            {int(k): int(v) for k, v in zip(*np.unique(counts, return_counts=True))}
            if counts is not None
            else None
        ),
        "block_max_histogram": (
            {"%d%d%d" % tuple(k): int(v)
             for k, v in zip(*np.unique(block_max, axis=0, return_counts=True))}
            if len(block_max)
            else {}
        ),
        "sign_positions": int((positions < 0).sum()) if len(positions) else 0,
        "split_positions": (
            int(((np.abs(positions) >> 7) > 0).sum()) if len(positions) else 0
        ),
        "max_abs_position": int(np.abs(positions).max()) if len(positions) else 0,
    }
    return stats


def asset_attribute_rows(
    path: str, representation_index: int, count=None, first=0, normal_bits=None,
    voxel_ndf=None, voxel_opacity=None,
):
    # type: (str, int, Optional[int], int, Optional[int], Optional[int], Optional[int]) -> Dict[str, object]
    """One representation's attribute rows, read from the file by this module alone.

    ``docs/FORMAT.md`` 5 puts a representation's records at its own ``attribute_offset`` with
    its own ``attribute_stride``, and the header flags say what the lanes mean; that is all this
    needs, so the answer is the fixture's opinion of the same bytes the product reads. The UV
    scale and bias come from the representation's ``PackedDecodeInfo`` row, which means a file
    with a decode info the writer never filled is visible here as zeros rather than as a
    silent pass.
    """
    parsed = read_back(path)
    if parsed["payload_unreadable"] is not None:
        raise AssertionError("the payload of %s does not decode: %s" % (path, parsed["payload_unreadable"]))
    reps = np.frombuffer(
        parsed["payload"][parsed["ranges"][ARRAY_NAMES[SLOT_REPRESENTATIONS]][0] :
                           parsed["ranges"][ARRAY_NAMES[SLOT_REPRESENTATIONS]][1]],
        dtype=REPRESENTATION_DTYPE,
    )
    index = int(representation_index)
    if not 0 <= index < len(reps):
        raise ValueError("representation %d is outside the %d rows of %s" % (index, len(reps), path))
    row = reps[index]
    stride = int(row["attribute_stride"])
    start = int(row["attribute_offset"])
    kind = "voxel" if int(row["type"]) == REPRESENTATION_TYPE_VOXEL else "mesh"
    if kind == "voxel":
        want = int(row["num_voxels"])
    else:
        want = int(row["num_verts"])
    if count is None:
        count = want
    count = min(int(count), want)
    if first < 0 or first + count > want:
        raise ValueError(
            "representation %d holds %d %s records, so rows %d..%d are not in it"
            % (index, want, kind, first, first + count)
        )
    stream = parsed["ranges"][ARRAY_NAMES[SLOT_ATTRIBUTES]]
    if start + (first + count) * stride > stream[1]:
        raise AssertionError(
            "representation %d reads to byte %d of an attribute stream that ends at %d"
            % (index, start + (first + count) * stride, stream[1])
        )
    lo = stream[0] + start + first * stride
    block = np.frombuffer(parsed["payload"][lo : lo + count * stride], dtype=np.uint8)
    infos = np.frombuffer(
        parsed["payload"][parsed["ranges"][ARRAY_NAMES[SLOT_DECODE_INFOS]][0] :
                           parsed["ranges"][ARRAY_NAMES[SLOT_DECODE_INFOS]][1]],
        dtype=DECODE_INFO_DTYPE,
    )
    info = infos[index] if index < len(infos) else None
    uv_sets = int(parsed["num_tex_coords"])
    scale = None if info is None else np.asarray(info["uv_scale"], dtype=np.float32)
    bias = None if info is None else np.asarray(info["uv_bias"], dtype=np.float32)
    out = decode_attribute_rows(
        block, stride,
        has_tangents=bool(parsed["has_tangents"]),
        has_vertex_colors=bool(parsed["has_vertex_colors"]),
        num_tex_coords=uv_sets,
        kind=kind,
        voxel_ndf=int(parsed["voxel_ndf"]) if voxel_ndf is None else int(voxel_ndf),
        voxel_opacity=int(parsed["voxel_opacity"]) if voxel_opacity is None else int(voxel_opacity),
        uv_scale=scale,
        uv_bias=bias,
        normal_bits=int(parsed["normal_bits"]) if normal_bits is None else int(normal_bits),
    )
    out["representation_index"] = index
    out["kind"] = kind
    out["offset"] = start
    out["row_first"] = int(first)
    out["row_count"] = int(count)
    out["representation_records"] = int(want)
    return out


def asset_material_ids(path: str, representation_index: int):
    # type: (str, int) -> np.ndarray
    """The material id of every element of one representation, expanded from its ranges.

    A reader answers this per element; the table stores it per run. Both directions are here
    because a fixture that only states runs cannot be compared against a product that answers
    per element, which is what ``AtreeResource.material_ids_of_representation`` does.
    """
    tables = asset_tables(path)
    reps = tables[ARRAY_NAMES[SLOT_REPRESENTATIONS]]
    ranges = tables[ARRAY_NAMES[SLOT_MATERIAL_RANGES]]
    index = int(representation_index)
    row = reps[index]
    first = int(row["first_material_range"])
    count = int(row["num_material_ranges"])
    total = int(row["num_tris"]) if int(row["type"]) == REPRESENTATION_TYPE_MESH else int(row["num_bricks"])
    out = np.zeros(max(0, total), dtype=np.int64)
    for entry in ranges[first : first + count]:
        start = int(entry["first_element"])
        length = int(entry["num_elements"])
        material = int(entry["material_index"])
        if start + length > total:
            raise AssertionError(
                "range %d..%d of representation %d runs past its %d elements"
                % (start, start + length, index, total)
            )
        out[start : start + length] = material
    return out


def span_targets_ok(node_field_edits, index_word_edits, declared):
    # type: (Sequence[Dict[str, object]], Sequence[Dict[str, object]], Dict[str, object]) -> bool
    """True when a declared reference knob has the evidence that says where it landed.

    ``FAULT_EXPECTATIONS`` calls these rows refuse because a lane or a word of the tree says
    something the table cannot answer. The knobs are ``node_fields`` and ``index_words``, so
    the declaration is only usable if at least one edit came back: a layout change that made
    the writer skip a knob would otherwise hand a rejection test a legal file.
    """
    if not declared.get("node_fields") and not declared.get("index_words"):
        return True
    return bool(node_field_edits or index_word_edits)


def verify_written(path: str, manifest: Dict[str, object]) -> Dict[str, object]:
    """Re-read a written asset and check header, counts, brick bits, attributes.

    The checks read the payload bytes back with the contract dtypes and compare them to
    the manifest the builder accumulated, so a field the builder filled in but the writer
    dropped, reordered or sized differently shows up as a mismatch instead of a passing
    test. They also re-derive the laws v5 states by construction rather than in a lane:
    one attribute stream whose blocks abut, a stride the header switches imply, a brick
    vertex offset that counts from its own row's first voxel, and a record byte that
    answers to the offset the evidence names.

    A fault knob does not switch these checks off. The structural checks that are
    unaffected by a knob (the 52 byte instance record, the array table, the brick
    bit fields) still have to hold, and the knob's own defect is checked from the
    other side: it must be present in the bytes, at the offset the manifest gives,
    and a chain knob must actually have reversed the chain it claims to have.
    """
    faults = manifest.get("faults") or {}
    declared = dict(faults.get("declared") or {})
    info = read_back(path, tail_hint=int(declared.get("tail_bytes", 0) or 0), faults=faults)
    problems: List[str] = []
    if info["flags"] != manifest["flags"]:
        problems.append("flags mismatch")
    if info["format_version"] != manifest.get("format_version", FORMAT_VERSION):
        problems.append("format_version mismatch")
    if info["header_size"] != HEADER_SIZE:
        problems.append("header size mismatch")
    if info["payload_size"] != manifest["payload_size"]:
        problems.append("payload_size mismatch")
    if info["counts"] != manifest["counts"]:
        problems.append("array counts mismatch: %s vs %s" % (info["counts"], manifest["counts"]))
    # The header claim and the blob are different numbers when the num_materials knob is on, and
    # the claim is the defect. Comparing the claim to the builder's list reports the knob as
    # corruption of the fixture's own file, so the blob is what has to match the list and the
    # claim is checked against the evidence below. A payload that never decodes holds no blob at
    # all, so there is nothing to compare and the read is skipped rather than scored.
    in_blob = info["num_materials_in_blob"]
    if in_blob is None:
        if info["material_names"]:
            problems.append("an unreadable payload still unpacked %d names" % len(info["material_names"]))
    else:
        if info["material_names"] != manifest["material_names"]:
            problems.append("material names mismatch")
        if in_blob != len(manifest["material_names"]):
            problems.append(
                "the name blob holds %d names, the builder made %d" % (in_blob, len(manifest["material_names"]))
            )
    if int(info["num_materials"]) != int(manifest["num_materials"]):
        problems.append(
            "num_materials on disk is %d, the manifest says the header was set to %d"
            % (int(info["num_materials"]), int(manifest["num_materials"]))
        )
    if int(info["file_size"]) != int(manifest["file_size"]):
        problems.append(
            "the file is %d bytes, the manifest recorded %d" % (int(info["file_size"]), int(manifest["file_size"]))
        )
    if info["num_tex_coords"] != manifest["num_tex_coords"]:
        problems.append("num_tex_coords mismatch")
    if info["has_tangents"] != manifest["has_tangents"]:
        problems.append("has_tangents mismatch")
    if info["has_vertex_colors"] != manifest["has_vertex_colors"]:
        problems.append("has_vertex_colors mismatch")
    if info["voxel_materials_mask"] != manifest["voxel_materials_mask"]:
        problems.append("voxel_materials_mask mismatch")
    if info["normal_bits"] != NORMAL_BITS or info["uv_bits"] != UV_BITS:
        problems.append("quantization bits are not %d/%d" % (NORMAL_BITS, UV_BITS))
    if info["ranges"][array_name(SLOT_ATTRIBUTES)][1] != info["counts"][array_name(SLOT_ATTRIBUTES)]:
        problems.append("attribute stream byte count is not the count the table states")

    payload = info["payload"]
    unreadable_payload = info.get("payload_unreadable")
    if unreadable_payload is not None:
        # A frame cut short by a knob leaves nothing to unpack: the checks below compare array
        # bytes, and there are none. The header claim, the recorded cut and the file size are the
        # defect, and they are checked above and at the tail of this function.
        return _finish_verify(problems, info, manifest, faults, payload_skips=True)

    # Instances: 52 bytes of transform plus max_scale, and nothing else (h 60-64). A
    # record that carries one more u32 moves every float below it, which the lane by
    # lane comparison catches as a mismatch rather than as a shifted read.
    inst_start, inst_bytes = array_range(info, SLOT_INSTANCES)
    if inst_bytes != array_count(info["counts"], SLOT_INSTANCES) * INSTANCE_DTYPE.itemsize:
        problems.append("instance array is not sized by a 52 byte record")
    if INSTANCE_DTYPE.itemsize != 52:
        problems.append("instance record is %d bytes, the builder static_asserts 52" % INSTANCE_DTYPE.itemsize)
    disk_instances = np.frombuffer(payload, dtype=INSTANCE_DTYPE, count=int(info["counts"][array_name(SLOT_INSTANCES)]), offset=inst_start)
    wanted = manifest["arrays"]["instances"]
    for index in range(len(disk_instances)):
        if index >= len(wanted):
            problems.append("more instances on disk than the builder made")
            break
        if not np.array_equal(disk_instances[index]["transform"], np.asarray(wanted[index]["transform"], dtype=np.float32)):
            problems.append("instance %d transform differs on disk" % index)
        if abs(float(disk_instances[index]["max_scale"]) - float(wanted[index]["max_scale"])) > 1e-5:
            problems.append("instance %d max_scale differs on disk" % index)

    # Nodes and their voxel chains, decoded from the bytes rather than trusted
    # from the builder: the chain must be fine to coarse and it must be the chain
    # the manifest says was written.
    node_count = int(info["counts"][array_name(SLOT_NODES)])
    disk_nodes = np.frombuffer(
        payload, dtype=NODE_DTYPE, count=node_count, offset=array_range(info, SLOT_NODES)[0]
    )
    disk_representations = np.frombuffer(
        payload, dtype=REPRESENTATION_DTYPE, count=array_count(info["counts"], SLOT_REPRESENTATIONS),
        offset=array_range(info, SLOT_REPRESENTATIONS)[0],
    )
    disk_chain = np.frombuffer(
        payload, dtype=np.uint32, count=array_count(info["counts"], SLOT_VOXEL_REPRESENTATION_INDICES),
        offset=array_range(info, SLOT_VOXEL_REPRESENTATION_INDICES)[0],
    )
    written = manifest.get("node_voxel_chains") or []
    evidence = manifest.get("chain_evidence") or []
    chain_knob = declared.get("chain_order")
    knob_nodes = declared.get("chain_nodes")
    knob_verified = 0
    if chain_knob not in (None, "fine_to_coarse") and not knob_nodes:
        problems.append("chain knob %r is declared for no node at all" % chain_knob)
    # A reference fault names the node it aims at, and the defect is on disk by construction:
    # the span runs past the array, a word names a row that is not there or is a mesh row, the
    # mesh lane names a voxel row, or the count says zero. Walking the tree as if none of that
    # happened would report the knob as corruption of the fixture's own file, so the affected
    # node is excused from the honest walk and checked from the other side below: the value the
    # evidence records has to be the value the bytes hold, at the offset they claim. A knob that
    # stopped firing then fails the check instead of producing a legal file that a rejection
    # test reads as a passing reader.
    node_field_edits = [e for e in (faults.get("node_field_edits") or []) if e.get("kind") == "node_field"]
    index_word_edits = [e for e in (faults.get("index_word_edits") or []) if e.get("kind") == "index_word"]
    edited_nodes = {int(e["node"]) for e in node_field_edits if e.get("node") is not None}
    edited_nodes |= {int(e["node"]) for e in index_word_edits if e.get("node") is not None}
    span_lane_edited = {
        int(e["node"]) for e in node_field_edits
        if e.get("node") is not None and e.get("field") in ("voxel_index_offset", "voxel_index_count")
    }
    # A record lane a knob moved is checked from the bytes further down, so the walks below
    # can excuse exactly the rows a fault made illegal. The type lane and the stride lane
    # are the two the node and attribute walks read as laws, and both have a record edit and
    # no node edit to point at, so their evidence is collected here rather than there.
    record_edits = [e for e in (faults.get("record_field_edits") or []) if e.get("kind") in RECORD_EDIT_KINDS]
    touched_bricks = set()
    edited_type_rows = set()
    edited_stride_rows = set()
    for edit in record_edits:
        if edit.get("kind") == "brick_word" and edit.get("brick") is not None:
            touched_bricks.add(int(edit["brick"]))
        if edit.get("kind") == "representation_field" and edit.get("representation") is not None:
            if edit.get("field") == "type":
                edited_type_rows.add(int(edit["representation"]))
            elif edit.get("field") == "attribute_stride":
                edited_stride_rows.add(int(edit["representation"]))
    if not span_targets_ok(node_field_edits, index_word_edits, declared):
        problems.append("a reference knob is declared with no edit evidence: %s" % sorted(declared))
    for index in range(node_count):
        row = disk_nodes[index]
        offset = int(row["voxel_index_offset"])
        count = int(row["voxel_index_count"])
        knob_here = chain_knob in ("as_listed", "reversed") and count >= 2 and (
            knob_nodes in (None, "all") or index in [int(v) for v in (knob_nodes or [])]
        )
        fault_here = index in edited_nodes
        if offset + count > len(disk_chain):
            if index not in span_lane_edited:
                problems.append("node %d chain runs past the index array" % index)
            continue
        chain = [int(c) for c in disk_chain[offset : offset + count]]
        if (
            written
            and index < len(written)
            and chain != [int(c) for c in written[index]]
            and not fault_here
        ):
            problems.append("node %d chain on disk is not the chain the builder wrote" % index)
        errors = []
        bad_word = False
        word_evidenced = False
        for representation in chain:
            if representation >= len(disk_representations):
                bad_word = True
                if not fault_here:
                    problems.append("node %d chain names representation %d out of range" % (index, representation))
                errors = []
                break
            if int(disk_representations[representation]["type"]) != REPRESENTATION_TYPE_VOXEL:
                bad_word = True
                # A row whose own type lane a knob moved is the defect this asset carries,
                # and the evidence for it is a record edit, not a node edit.
                if representation in edited_type_rows:
                    word_evidenced = True
                if not fault_here and not word_evidenced:
                    problems.append("node %d chain names the mesh representation %d as a voxel level" % (index, representation))
                errors = []
                break
            errors.append(float(disk_representations[representation]["lod_error"]))
        if bad_word and not word_evidenced and not any(
            int(e["node"]) == index for e in index_word_edits if e.get("node") is not None
        ):
            problems.append("node %d span names a row it cannot read with no evidence for it" % index)
        if errors and any(b < a for a, b in zip(errors, errors[1:])):
            descending = True
        else:
            descending = False
        if descending and not knob_here:
            problems.append("node %d voxel chain is not fine to coarse: %s" % (index, errors))
        mesh = int(row[NODE_MESH_FIELD])
        mesh_edit = any(
            int(e["node"]) == index and e.get("field") == NODE_MESH_FIELD for e in node_field_edits
        )
        if mesh != int(K_INVALID_INDEX) and mesh >= len(disk_representations) and not mesh_edit:
            problems.append("node %d mesh representation index %d is out of range" % (index, mesh))
        if int(row["instance_index"]) != int(K_INVALID_INDEX) and int(row["instance_index"]) >= len(disk_instances):
            problems.append("node %d instance index %d is out of range" % (index, int(row["instance_index"])))
        if knob_here:
            knob_verified += 1
            # The knob promised a chain that is not the honest order. Check that it
            # really got written that way, so a layout change that quietly stops the
            # knob firing fails here instead of producing a legal file a rejection
            # test then reads as a passing reader.
            record = evidence[index] if index < len(evidence) else None
            if record is None:
                problems.append("node %d has no chain evidence for its order knob" % index)
            elif list(record["written"]) != chain:
                problems.append("node %d chain evidence is not the chain on disk" % index)
            elif list(record["written"]) == list(record["honest_order"]):
                problems.append("node %d order knob changed nothing" % index)
            if record is not None and record["direction"] == "descending" and not descending:
                problems.append("node %d is labelled descending but reads as %s" % (index, errors))
    # Every recorded edit has to be the byte on disk, at the offset the manifest gives.
    for edit in node_field_edits:
        at = int(edit["node"])
        if at >= node_count:
            problems.append("node field edit names node %d, the file has %d" % (at, node_count))
            continue
        hold = int(disk_nodes[at][edit["field"]])
        if hold != int(edit["written_value"]):
            problems.append(
                "node %d lane %s reads %d on disk, the evidence says %d"
                % (at, edit["field"], hold, int(edit["written_value"]))
            )
    for edit in index_word_edits:
        at = int(edit["position"])
        if at >= len(disk_chain):
            problems.append("index word edit names position %d, the array holds %d" % (at, len(disk_chain)))
            continue
        hold = int(disk_chain[at])
        if hold != int(edit["written_value"]):
            problems.append(
                "index word %d reads %d on disk, the evidence says %d" % (at, hold, int(edit["written_value"]))
            )
    if chain_knob in ("as_listed", "reversed") and knob_verified == 0:
        problems.append("chain order knob %r fired on no node" % chain_knob)
    # ``record_edits`` and the three sets read off it came from above, before the node walk:
    # the brick and attribute walks excuse exactly the rows a fault made illegal.

    # Bricks: the words on disk are the words pack() built, and the two laws a row states
    # by construction hold in the bytes -- a brick's occupancy is its mask's bit count and
    # the next brick starts where it ended, counting from the row's first voxel (h 131-133).
    # A brick a knob edited is excused from both, because breaking them is the defect.
    brick_start = info["ranges"][array_name(SLOT_BRICKS)][0]
    brick_count = int(info["counts"][array_name(SLOT_BRICKS)])
    brick_tables = ((manifest.get("arrays") or {}).get("expected") or {}).get("brick_tables") or []
    reached_bricks = 0
    for table in brick_tables:
        words = np.asarray(table["words"], dtype=np.uint32).reshape(-1, 5)
        count = int(len(words))
        first = int(table["brick_offset"])
        if first + count > brick_count:
            problems.append(
                "representation %d names bricks %d..%d, the array holds %d"
                % (int(table["representation_index"]), first, first + count - 1, brick_count)
            )
            continue
        reached_bricks += count
        base = brick_start + first * BRICK_DTYPE.itemsize
        disk = np.frombuffer(payload, dtype="<u4", count=count * 5, offset=base).reshape(count, 5)
        keep = [i for i in range(count) if (first + i) not in touched_bricks]
        if keep and not np.array_equal(disk[keep], words[keep]):
            problems.append("brick words differ on disk for representation %d" % int(table["representation_index"]))
        for i in range(count):
            if (first + i) in touched_bricks:
                continue
            unpacked = unpack_brick_words([int(v) for v in disk[i]])
            if unpacked["mask"] != int(table["masks"][i]):
                problems.append("brick %d of representation %d has a different mask" % (i, int(table["representation_index"])))
            if tuple(int(v) for v in unpacked["position"]) != tuple(int(v) for v in table["positions"][i]):
                problems.append("brick %d of representation %d has a different position" % (i, int(table["representation_index"])))
            if unpacked["vertex_offset"] != int(table["vertex_offsets"][i]):
                problems.append("brick %d of representation %d has a different vertex offset" % (i, int(table["representation_index"])))
            occupancy = int(popcount_bulk(np.asarray([unpacked["mask"]], dtype=np.uint64))[0])
            if occupancy != len(offsets_in_mask_order(unpacked["mask"])):
                problems.append("brick %d of representation %d decodes to a different occupancy" % (i, int(table["representation_index"])))
            if i + 1 < count and int(table["vertex_offsets"][i + 1]) != int(table["vertex_offsets"][i]) + occupancy:
                problems.append("brick %d of representation %d does not hand its successor the next voxel" % (i, int(table["representation_index"])))
        if count and first not in touched_bricks and int(disk[0][4]) != 0:
            problems.append(
                "representation %d starts its brick table at voxel offset %d, not 0"
                % (int(table["representation_index"]), int(disk[0][4]))
            )
    if reached_bricks != brick_count:
        problems.append("the brick array holds %d records, the rows reach %d" % (brick_count, reached_bricks))

    # The one attribute stream: every block starts where the previous one ended, the width
    # is the one the header switches imply, and a row's own pair of lanes agrees with where
    # its block sits. pad_bytes is the only gap the writer can put in it, and only on request.
    stream_start = info["ranges"][array_name(SLOT_ATTRIBUTES)][0]
    stream_count = int(info["counts"][array_name(SLOT_ATTRIBUTES)])
    stride = int(manifest["attribute_stride"])
    implied = attribute_stride_for(bool(info["has_tangents"]), int(info["num_tex_coords"]))
    if stride != implied:
        problems.append("attribute stride %d is not the %d the header spells" % (stride, implied))
    if int(manifest["num_tex_coords"]) != int(info["num_tex_coords"]) or bool(manifest["has_tangents"]) != bool(info["has_tangents"]):
        problems.append("the manifest and the header disagree about the attribute form")
    pad = int(declared.get("attribute_pad_bytes", 0) or 0)
    if pad:
        if payload[stream_start + stream_count - pad :] != b"\x5a" * pad:
            problems.append("the attribute pad is not the bytes the knob wrote")
    covered = stream_start
    for entry in manifest["attributes"]:
        records = int(entry["records"])
        start = int(entry["first_record"]) * stride
        if start != int(entry["offset"]):
            problems.append(
                "%s representation %d claims offset %d but follows %d records of %d bytes"
                % (entry["kind"], int(entry["representation_index"]), int(entry["offset"]), int(entry["first_record"]), stride)
            )
        base = stream_start + start
        if base + records * stride > stream_start + stream_count - pad:
            problems.append(
                "%s representation %d runs past the attribute stream" % (entry["kind"], int(entry["representation_index"]))
            )
            continue
        covered = base + records * stride
        chunk = payload[base : base + stride] if records else b""
        if chunk != bytes(entry["bytes"]):
            problems.append("%s attribute bytes differ for representation_index %d" % (entry["kind"], entry["representation_index"]))
        last = payload[base + (records - 1) * stride : base + records * stride] if records else b""
        if last != bytes(entry["last_bytes"]):
            problems.append("%s last attribute bytes differ for representation_index %d" % (entry["kind"], entry["representation_index"]))
        row = int(entry["representation_index"])
        if row < len(disk_representations):
            disk_row = disk_representations[row]
            if int(disk_row["attribute_offset"]) != start:
                problems.append(
                    "representation %d attribute offset is %d on disk, the stream places it at %d"
                    % (row, int(disk_row["attribute_offset"]), start)
                )
            # A stride fault moves the row's claim and nothing else: the stream is still laid
            # out at the header width, so the byte checks above hold and only this lane lies.
            if int(disk_row["attribute_stride"]) != stride and row not in edited_stride_rows:
                problems.append(
                    "representation %d attribute stride is %d on disk, the header implies %d"
                    % (row, int(disk_row["attribute_stride"]), stride)
                )
            want_records = (
                int(disk_row["num_verts"])
                if int(disk_row["type"]) == REPRESENTATION_TYPE_MESH
                else int(disk_row["num_voxels"])
            )
            if want_records != records:
                problems.append("representation %d holds %d attribute records, the row says %d" % (row, records, want_records))
        # UV words must live inside bias + q * scale for the representation decode info.
        # A row with no records has no word to read, which is the empty voxel row's shape:
        # the checks above hold on an empty chunk and the stream position still advances by
        # nothing, so only the byte wise probe below has to be skipped.
        uv_sets = int(info["num_tex_coords"])
        if uv_sets and records:
            decode = [d for d in manifest["decode_infos"] if d["representation_index"] == entry["representation_index"]]
            if decode:
                bias = decode[0]["bias"]
                scale = decode[0]["scale"]
                uv_base = stride - 4 * uv_sets
                for uv_index in range(uv_sets):
                    for comp in range(2):
                        at = uv_base + 4 * uv_index + 2 * comp
                        q = int(chunk[at]) | (int(chunk[at + 1]) << 8)
                        low = float(bias[uv_index][comp])
                        high = low + 65535.0 * float(scale[uv_index][comp])
                        value = low + q * float(scale[uv_index][comp])
                        if not (low - 1e-5 <= value <= high + 1e-5):
                            problems.append("uv out of range for representation_index %d" % entry["representation_index"])
    if covered != stream_start + stream_count - pad:
        problems.append(
            "the attribute stream holds %d bytes past its last block end at %d"
            % (stream_start + stream_count - pad - covered, covered - stream_start)
        )

    # Every recorded record edit has to be the four bytes at the payload offset it names,
    # which is the whole of a representation, range or brick fault from this side.
    for edit in record_edits:
        at = int(edit["payload_offset"])
        if at + 4 > len(payload):
            problems.append(
                "record edit %s names payload offset %d of a %d byte payload" % (edit.get("field"), at, len(payload))
            )
            continue
        hold = int(struct.unpack_from("<I", payload, at)[0])
        if hold != int(edit["written_value"]):
            problems.append(
                "record edit %s reads %d on disk, the evidence says %d" % (edit.get("field"), hold, int(edit["written_value"]))
            )
        if bytes.fromhex(str(edit["hex"])) != payload[at : at + 4]:
            problems.append("record edit %s hex is not the four bytes on disk" % edit.get("field"))

    _check_claims(problems, info, manifest, faults, declared)
    if problems:
        raise AssertionError("; ".join(problems[:6]))
    return info


def _check_claims(problems, info, manifest, faults, declared):
    # type: (List[str], Dict[str, object], Dict[str, object], Dict[str, object], Dict[str, object]) -> None
    """Fault presence: every declared byte edit has to be in the file at the offset the
    manifest claims, and no undeclared one may be.

    A knob that stopped firing because the layout moved would otherwise hand a rejection test a
    legal file and let it report that the reader accepted a corrupt one. These are the checks
    that need no payload, so they run for a truncated frame too.
    """
    want_tail = int(declared.get("tail_bytes", 0) or 0)
    if int(info["trailing_bytes"]) != want_tail:
        problems.append(
            "file carries %d bytes past payload_size, the manifest declared %d"
            % (int(info["trailing_bytes"]), want_tail)
        )
    if want_tail:
        edit = [e for e in faults.get("byte_edits") or [] if e["kind"] == "tail_bytes"]
        if not edit:
            problems.append("tail_bytes knob has no byte edit evidence")
        elif int(edit[0]["offset"]) + want_tail != int(info["file_size"]):
            problems.append(
                "tail evidence offset %d plus %d bytes is not the file size %d"
                % (int(edit[0]["offset"]), want_tail, int(info["file_size"]))
            )
    want_bits = int(declared.get("unknown_flag_bits", 0) or 0)
    if int(info["unknown_flag_bits"]) != want_bits:
        problems.append(
            "flags carry unknown bits 0x%x, the manifest declared 0x%x"
            % (int(info["unknown_flag_bits"]), want_bits)
        )
    num_materials = int(info["num_materials"])
    clean_mask = int(manifest.get("voxel_materials_mask_clean", info["voxel_materials_mask"]))
    extra = int(info["voxel_materials_mask"]) & ~clean_mask & ((1 << 64) - 1)
    want_mask = int(declared.get("mask_bits_above_num_materials", 0) or 0)
    if want_mask:
        expected_extra = ((1 << want_mask) - 1) << num_materials
        if extra != expected_extra:
            problems.append(
                "mask bits above num_materials are 0x%x, expected 0x%x" % (extra, expected_extra)
            )
        if extra & ((1 << num_materials) - 1):
            problems.append("mask knob set a bit at or below num_materials, which is not its lane")
    elif extra:
        problems.append("undeclared bits above num_materials in the mask: 0x%x" % extra)
    if not declared and (info["trailing_bytes"] or info["unknown_flag_bits"]):
        problems.append("honest manifest but the file has byte faults")

    if problems:
        raise AssertionError("; ".join(problems[:6]))
    return info


def _finish_verify(problems, info, manifest, faults, payload_skips):
    # type: (List[str], Dict[str, object], Dict[str, object], Dict[str, object], bool) -> Dict[str, object]
    """The header half of the verification, for a file whose payload does not decode.

    A frame truncated by a knob cannot answer anything about array bytes, but it still has to
    answer the three questions the knob is about: what the header promised, whether the cut is
    recorded as an edit at a real offset, and whether the file on disk is short by exactly what
    the evidence says. Those are the assertions a rejection test reads, so they run here and the
    payload walk is skipped.
    """
    declared = dict(faults.get("declared") or {})
    cut_bytes = int(declared.get("frame_truncated_bytes", 0) or 0)
    if not cut_bytes:
        problems.append("an unreadable payload with no frame_truncated_bytes declaration")
    _check_claims(problems, info, manifest, faults, declared)
    cut = [e for e in faults.get("byte_edits") or [] if e.get("kind") == "frame_truncated"]
    if len(cut) != 1:
        problems.append("frame_truncated_bytes has %d byte edit records, not 1" % len(cut))
    else:
        edit = cut[0]
        if int(edit["width"]) != cut_bytes:
            problems.append(
                "frame cut evidence is %d bytes wide, the declaration says %d" % (int(edit["width"]), cut_bytes)
            )
        if len(str(edit["dropped_hex"])) // 2 != cut_bytes:
            problems.append(
                "frame cut evidence hex holds %d bytes, the declaration says %d"
                % (len(str(edit["dropped_hex"])) // 2, cut_bytes)
            )
        # The file stops exactly where the evidence says the frame stops, which is the whole
        # defect: a reader that trusts payload_size, or the compressed flag, runs off the end.
        # The cut itself is measured against the frame on disk, not against a file that was
        # never written, so the two numbers that have to agree are the offset and the size.
        stop = HEADER_SIZE + int(edit["frame_bytes_on_disk"])
        if int(info["file_size"]) != stop + int(declared.get("tail_bytes", 0) or 0):
            problems.append(
                "file is %d bytes, the evidence says the frame ends at %d"
                % (int(info["file_size"]), stop)
            )
        if int(edit["offset"]) != stop:
            problems.append(
                "frame cut is recorded at offset %d, the frame on disk ends at %d"
                % (int(edit["offset"]), stop)
            )
        if int(edit["declared_payload_size"]) != int(manifest["payload_size"]):
            problems.append(
                "the cut evidence says payload_size %d, the header carries %d"
                % (int(edit["declared_payload_size"]), int(manifest["payload_size"]))
            )
    if int(info["flags"]) & FLAG_COMPRESSED != FLAG_COMPRESSED:
        problems.append("a truncated frame is not spelled compressed")
    if problems:
        raise AssertionError("; ".join(problems[:6]))
    info["payload_checks_skipped"] = "frame truncated by a knob"
    return info
