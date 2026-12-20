"""Test only reference oracle for the .atree format, not a shipping code path.

Owner: dev4. This module was written to contract section 8, which asked the CLI
branch to be importable and testable before dev1's :mod:`atreeviewer.core` existed.
That condition is gone: the real reader is the production path and a default self
test run that falls back to this file is a failure (contract section 9.4), so the
module stays here only as an independent second implementation that
``tests/test_format_synthetic.py`` and ``FallbackParityTest`` in
``tests/test_cli_end_to_end.py`` cross check the real reader against. The CLI only
reaches it when ``atreeviewer.core`` cannot be imported at all,
and ``stats`` reports which backend is live so a mixed state is never silent.

Implemented subset of contract section 3: header and array table parsing, node
walks, representation lists, representation space rules, instance transforms and
geometry decode (bricks, octahedral normals, tangents, RGBA8 colors, quantized
UVs). Only the standard library and numpy are used; no Qt, no wgpu.

Format 5 only. The container layout here is re-derived field by field from
``ARP/Source/AssemblyTree/Builder/AssemblyTreeResources.cpp`` (``struct FileHeader``
with its ``static_assert(sizeof(FileHeader) == 168)``, the ``kElementSizes`` table and
``FormatVersion`` in ``AssemblyTreeDefinitions.h``), and it is deliberately spelled as a
list of ``(name, offset)`` scalars read with :func:`struct.unpack_from` rather than as a
numpy record dtype: ``core.container`` reaches the same bytes through ``HEADER_DTYPE``, so
the two implementations agree only if the layout really is what the builder writes. The
header tiling is asserted at import (see ``HEADER_TILING``), which is the oracle's side of
the same ``static_assert``.

Three v5 facts are semantic rather than arithmetical, and each is stated where it is used.
A representation row says what it is with a plain ``type`` enum -- 0 for a mesh, 1 for
voxels -- and not with one bit of a flag word, so nothing here masks that field. Mesh
vertices and voxels share the eleventh array and one record layout, so a row's
``attribute_offset`` and ``attribute_stride`` answer for both kinds and there is one stream
base to find rather than two. ``PackedBrick``'s ``vertexOffset`` counts from the
representation's own first voxel, which is why the first brick of every voxel representation
in a written file starts at 0; the record index into the shared stream is that offset plus
the row's own base. The header itself is unchanged through ``counts``: the table lost its
twelfth entry, so the block ends at 164 and the struct's last four bytes hold nothing this
reader reads.

A node's ``voxel_index_offset`` range is stored **fine to coarse**, LOD0 first. The viewer
order is that same stored order (ruling D), so :meth:`FallbackResource.representations` walks the
span as the container wrote it and adds no sort, exactly as ``core.model.HierarchyIndex``
does; a reader that sorts the errors invents an order the file never stated and cannot
recover a stored tie.
"""

from __future__ import annotations

import math
import os
import struct
from typing import Dict, List, Optional, Sequence, Tuple

import numpy as np

MAGIC = b"ATRE"
HEADER_SIZE = 168
CONTAINER_VERSION = 2
#: The one format version this build reads, spelled as a tuple because the refusal message
#: quotes the accepted set. A container of any other version gets that one generic sentence:
#: there is no second path here for an older layout and no older-format wording to tell apart.
SUPPORTED_FORMAT_VERSIONS = (5,)
FLAG_COMPRESSED = 1
FLAG_KNOWN_BITS = FLAG_COMPRESSED
INVALID_INDEX = 0xFFFFFFFF
MAX_ARRAYS = 11

#: ``PackedRepresentation::type`` in ``AssemblyTreeDefinitions.h`` through the builder's
#: ``PackedRepresentation``: an ordinary enum, so a row is one kind and nothing masks bits
#: out of this field to decide it.
REPRESENTATION_TYPE_MESH = 0
REPRESENTATION_TYPE_VOXEL = 1

#: The header rules ``core.container.Header.validate`` enforces on the fields this
#: reader used to take on trust, restated with the numbers spelled out for the same
#: reason ``ARRAY_NAMES`` is: an oracle that imports the production constants cannot
#: disagree with the reader it checks, and ``FallbackParityTest`` is the thing that
#: notices when the two tables drift.
NORMAL_BITS_STORED = 8
UV_BITS_STORED = 16
MAX_TEX_COORDS = 4
MAX_MATERIAL_NAME_BLOB = 1 << 24

#: Deliberately spelled out again instead of imported from atreeviewer.core.container
#: (ARRAY_NAMES and ARRAY_ELEMENT_SIZES live there too): an oracle that reuses the
#: production table cannot disagree with it, and the point of this file is to read the
#: header twice. FallbackParityTest asserts the two tables still say the same thing.
#: The eleven counts are read in this order and the payload is a concatenation of the
#: eleven arrays in it, which is the order ``serialize`` appends them and ``kElementSizes``
#: is indexed in ``AssemblyTreeResources.cpp``. ``attributes`` is one byte blob shared by
#: mesh vertices and voxels: the two streams this replaced were merged, so there is one
#: array after ``bricks`` and not two.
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
#: ``kElementSizes`` in ``AssemblyTreeResources.cpp``: 1, sizeof(PackedInstance) == 52,
#: sizeof(PackedNode) == 76, 4, sizeof(PackedRepresentation) == 56,
#: sizeof(PackedMaterialRange) == 12, sizeof(PackedDecodeInfo) == 64, sizeof(float3) == 12,
#: sizeof(uint32_t) == 4, sizeof(PackedBrick) == 20, 1. The representation record is 56 and
#: not 64: it carries one ``type`` where the wider record carried a flag word and two
#: attribute-stream fields, because there is one stream and one layout for both kinds.
ELEMENT_SIZES = (1, 52, 76, 4, 56, 12, 64, 12, 4, 20, 1)

#: ``(name, struct code, byte offset)`` for each header scalar, in header order. The
#: two 64 bit fields sit at 16 and 24, ``numMaterials`` follows the bounds block at 116,
#: and the eleven counts of the array table start at 120; ``static_assert(sizeof(FileHeader)
#: == 168)`` leaves the last four bytes with no named field in the builder struct.
HEADER_SCALARS = (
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
    ("num_materials", "<I", 116),
)
#: ``(name, struct code, byte offset, element count)`` for the inline vectors.
HEADER_VECTORS = (
    ("mesh_bounds_min", "<3f", 76),
    ("mesh_bounds_max", "<3f", 88),
    ("mesh_sphere", "<4f", 100),
)
COUNTS_OFFSET = 120
_COUNT_SIZE = 4

#: Every byte of the header, as ``(name, offset, size)``, including the magic and the
#: eleven counts. ``struct FileHeader`` has no padding, so these have to tile ``[0,
#: HEADER_SIZE)`` exactly: a gap or an overlap here means this table and the builder
#: struct disagree even when every single field offset was copied correctly, which is
#: the mistake a per field assert cannot catch. The four bytes after the count block are
#: the struct's own tail -- ``counts[kArrayCount]`` ends at 164 and the assert says 168 --
#: and they are tiled here so the tiling stays honest about it. They are never read and
#: never validated: a writer is free to leave them as anything, and refusing a value this
#: format assigns them no meaning would be the reader inventing a rule.
UNCOUNTED_TAIL_BYTES = 4
HEADER_TILING = (
    ("magic", 0, 4),
    ("container_version", 4, 4),
    ("format_version", 8, 4),
    ("flags", 12, 4),
    ("payload_size", 16, 8),
    ("voxel_materials_mask", 24, 8),
    ("num_rays", 32, 4),
    ("ray_backup", 36, 4),
    ("separable", 40, 4),
    ("voxel_ndf", 44, 4),
    ("voxel_opacity", 48, 4),
    ("normal_precision", 52, 4),
    ("normal_bits", 56, 4),
    ("uv_bits", 60, 4),
    ("num_tex_coords", 64, 4),
    ("has_tangents", 68, 4),
    ("has_vertex_colors", 72, 4),
    ("mesh_bounds_min", 76, 12),
    ("mesh_bounds_max", 88, 12),
    ("mesh_sphere", 100, 16),
    ("num_materials", 116, 4),
    ("counts", 120, _COUNT_SIZE * MAX_ARRAYS),
    ("unused_tail", 164, UNCOUNTED_TAIL_BYTES),
)


def _assert_layout() -> None:
    cursor = 0
    for name, offset, size in HEADER_TILING:
        if offset != cursor:
            raise AtreeFormatError(
                "header layout: %s starts at %d, the field before it ends at %d"
                % (name, offset, cursor)
            )
        cursor += size
    if cursor != HEADER_SIZE:
        raise AtreeFormatError(
            "header layout: the fields cover %d bytes, the builder asserts %d"
            % (cursor, HEADER_SIZE)
        )
    for name, code, offset in HEADER_SCALARS:
        width = struct.calcsize(code)
        named = [entry for entry in HEADER_TILING if entry[0] == name]
        if not named or named[0][1] != offset or named[0][2] != width:
            raise AtreeFormatError(
                "header layout: %s is read at offset %d width %d, the tiling says %r"
                % (name, offset, width, named)
            )
    for name, code, offset in HEADER_VECTORS:
        width = struct.calcsize(code)
        named = [entry for entry in HEADER_TILING if entry[0] == name]
        if not named or named[0][1] != offset or named[0][2] != width:
            raise AtreeFormatError(
                "header layout: %s is read at offset %d width %d, the tiling says %r"
                % (name, offset, width, named)
            )
    if struct.calcsize("<%dI" % MAX_ARRAYS) != _COUNT_SIZE * MAX_ARRAYS:
        raise AtreeFormatError(
            "header layout: the count block is not %d u32" % MAX_ARRAYS
        )
    # The unread tail is all that stands between the last count and the end of the struct, so
    # a table that drops it or stretches it disagrees with the builder's ``static_assert`` even
    # though every named field still lands where the header says.
    tail = HEADER_TILING[-1]
    if tail[0] != "unused_tail" or tail[1] != COUNTS_OFFSET + _COUNT_SIZE * MAX_ARRAYS:
        raise AtreeFormatError("header layout: the count block does not end where the tail begins")
    if tail[2] != UNCOUNTED_TAIL_BYTES:
        raise AtreeFormatError(
            "header layout: the unread tail is %d bytes, the builder leaves %d"
            % (tail[2], UNCOUNTED_TAIL_BYTES)
        )


#: Element records of the payload arrays, restated from the builder structs:
#: ``PackedInstance`` (52: ``transform[3][4]`` then ``maxScale``), ``PackedNode`` (76),
#: ``PackedRepresentation`` (56), ``PackedMaterialRange`` (12), ``PackedDecodeInfo`` (64),
#: ``PackedBrick`` (20).
INSTANCE_DTYPE = np.dtype([("transform", "<f4", (3, 4)), ("max_scale", "<f4")])
NODE_DTYPE = np.dtype(
    [
        ("bounds_min", "<f4", (3,)),
        ("bounds_max", "<f4", (3,)),
        ("lod_sphere", "<f4", (4,)),
        ("lod_error", "<f4"),
        # ``parentMinError`` in the builder: the finest error of the parent's
        # representations, not this node's own parent error. The name is the viewer
        # contract's and stays until docs/NAMING.md retires it.
        ("parent_lod_error", "<f4"),
        ("mip_level", "<u4"),
        ("child0", "<u4"),
        ("child1", "<u4"),
        ("instance_index", "<u4"),
        ("mesh_representation_index", "<u4"),
        # ``voxelIndexOffset``/``voxelIndexCount``: the node's voxel levels in the
        # shared index array, stored fine to coarse (LOD0 first).
        ("voxel_index_offset", "<u4"),
        ("voxel_index_count", "<u4"),
    ]
)
#: ``PackedRepresentation`` (``AssemblyTreeResources.h`` with its
#: ``static_assert(sizeof(PackedRepresentation) == 56)``): one mesh or one voxel LOD level,
#: fourteen explicit 32 bit fields and one float. ``type`` is the kind -- 0 mesh, 1 voxel --
#: an ordinary enum rather than a bit to mask. The mesh group is zero for a voxel row and the
#: voxel group zero for a mesh row, and ``attribute_offset``/``attribute_stride`` place the
#: row's records in the one shared ``attributes`` array for both kinds.
REPRESENTATION_DTYPE = np.dtype(
    [
        ("type", "<u4"),
        ("lod_error", "<f4"),
        ("decode_info_index", "<u4"),
        ("first_material_range", "<u4"),
        ("num_material_ranges", "<u4"),
        ("num_verts", "<u4"),
        ("position_offset", "<u4"),
        ("num_tris", "<u4"),
        ("index_offset", "<u4"),
        ("num_voxels", "<u4"),
        ("brick_offset", "<u4"),
        ("num_bricks", "<u4"),
        ("attribute_offset", "<u4"),
        ("attribute_stride", "<u4"),
    ]
)
MATERIAL_RANGE_DTYPE = np.dtype(
    [("first_element", "<u4"), ("num_elements", "<u4"), ("material_index", "<u4")]
)
DECODE_INFO_DTYPE = np.dtype(
    [("uv_scale", "<f4", (4, 2)), ("uv_bias", "<f4", (4, 2))]
)
BRICK_DTYPE = np.dtype(
    [("voxel_mask", "<u4", (2,)), ("position_and_max", "<u4", (2,)), ("vertex_offset", "<u4")]
)
#: ``PackedBrick`` keeps its bit layout: ``voxelMask`` is the 64 bit occupancy mask
#: bit-reversed per word, ``[0]`` holding slots 63..32 and ``[1]`` slots 31..0, and
#: ``positionAndMax`` is UE's ``PositionAndBrickMax`` -- max x, y, z minus one in two bits
#: each, then x, y, z in 19 signed bits. What changed is what ``vertexOffset`` counts: it is
#: the index of the brick's first voxel **relative to the representation's own first voxel**,
#: so it is 0 for the first brick of every voxel representation, and the position in the
#: shared attribute stream is the row's base plus this number.

_RECORD_DTYPES = {
    "instances": INSTANCE_DTYPE,
    "nodes": NODE_DTYPE,
    "representations": REPRESENTATION_DTYPE,
    "material_ranges": MATERIAL_RANGE_DTYPE,
    "decode_infos": DECODE_INFO_DTYPE,
    "bricks": BRICK_DTYPE,
}


def _assert_tables() -> None:
    """The record widths have to be the widths ``ELEMENT_SIZES`` claims."""
    if len(ARRAY_NAMES) != MAX_ARRAYS or len(ELEMENT_SIZES) != MAX_ARRAYS:
        raise AtreeFormatError("the array table is not eleven entries long")
    if len(set(ARRAY_NAMES)) != MAX_ARRAYS:
        raise AtreeFormatError("the array table names an array twice")
    for name, width in _RECORD_DTYPES.items():
        if name not in ARRAY_NAMES:
            raise AtreeFormatError("unknown array in the record table: %s" % name)
        if ELEMENT_SIZES[ARRAY_NAMES.index(name)] != width.itemsize:
            raise AtreeFormatError(
                "array %s is %d bytes in the size table, its record is %d bytes"
                % (name, ELEMENT_SIZES[ARRAY_NAMES.index(name)], width.itemsize)
            )
    # ``mesh_positions`` is a float3 element (12) held as a flat float32 array.
    if ELEMENT_SIZES[ARRAY_NAMES.index("mesh_positions")] != 12:
        raise AtreeFormatError("mesh positions are not three floats per entry")
    for index, name in enumerate(ARRAY_NAMES):
        if name in ("material_names", "attributes"):
            if ELEMENT_SIZES[index] != 1:
                raise AtreeFormatError("byte array %s is not one byte per element" % name)


_REV8 = np.zeros(256, dtype=np.uint64)
for _i in range(256):
    _v = _i
    _r = 0
    for _ in range(8):
        _r = (_r << 1) | (_v & 1)
        _v >>= 1
    _REV8[_i] = np.uint64(_r)
_POP8 = np.array([bin(i).count("1") for i in range(256)], dtype=np.int64)


def bitreverse32(values: np.ndarray) -> np.ndarray:
    arr = np.asarray(values, dtype=np.uint64) & np.uint64(0xFFFFFFFF)
    return (
        (_REV8[(arr & np.uint64(0xFF)).astype(np.uint8)] << np.uint64(24))
        | (_REV8[((arr >> np.uint64(8)) & np.uint64(0xFF)).astype(np.uint8)] << np.uint64(16))
        | (_REV8[((arr >> np.uint64(16)) & np.uint64(0xFF)).astype(np.uint8)] << np.uint64(8))
        | _REV8[((arr >> np.uint64(24)) & np.uint64(0xFF)).astype(np.uint8)]
    )


def popcount64(values: np.ndarray) -> np.ndarray:
    arr = np.asarray(values, dtype=np.uint64)
    out = np.zeros(arr.shape, dtype=np.int64)
    for shift in range(8):
        out += _POP8[(((arr >> np.uint64(shift * 8)) & np.uint64(0xFF)).astype(np.uint8))]
    return out


def sign_extend(values: np.ndarray, bits: int) -> np.ndarray:
    arr = np.asarray(values, dtype=np.int64) & ((1 << bits) - 1)
    limit = 1 << (bits - 1)
    return np.where(arr >= limit, arr - (1 << bits), arr)


def unpack_brick(word0: int, word1: int, low: int, high: int) -> Dict[str, object]:
    """Inverse of the packed PackedBrick words for one brick.

    ``word0``/``word1`` are the two stored uint32 words of ``voxelMask`` in file
    order: word 0 holds bit slots 63..32 and word 1 holds slots 31..0, each
    individually bit reversed. ``low``/``high`` are the two words of
    ``positionAndMax``. Returns the set bit slots in ascending order, the signed
    brick origin in voxel units, the decoded blockMax per axis and the per bit
    voxel offset. Kept scalar so a test can compare it against a hand written
    expectation without numpy noise.
    """

    words = (bitreverse32(np.uint64(word0)) << np.uint64(32)) | bitreverse32(np.uint64(word1))
    value = int(np.asarray(words).reshape(-1)[0])
    bits = [bit for bit in range(64) if (value >> bit) & 1]
    low = int(low) & 0xFFFFFFFF
    high = int(high) & 0xFFFFFFFF
    position = (
        int(sign_extend((low >> 6) & ((1 << 19) - 1), 19)),
        int(sign_extend(((low >> 25) | (high << 7)) & ((1 << 19) - 1), 19)),
        int(sign_extend((high >> 12) & ((1 << 19) - 1), 19)),
    )
    block_max = ((low & 3) + 1, ((low >> 2) & 3) + 1, ((low >> 4) & 3) + 1)
    offsets = [(bit & 3, (bit >> 2) & 3, (bit >> 4) & 3) for bit in bits]
    return {
        "mask": value,
        "bits": bits,
        "offsets": offsets,
        "position": position,
        "block_max": block_max,
        "count": len(bits),
    }


def positions_bounds(positions: np.ndarray) -> np.ndarray:
    """(2, 3) float32 min/max of a point cloud, zeros for an empty cloud.

    ``core.model.positions_bounds`` is what the production geometry carries, and the oracle
    has to state the same rule with its own code: an empty representation whose bounds came back as
    NaN would be reported as a box the file never described, and a min over an empty axis is
    exactly that.
    """
    points = np.asarray(positions, dtype=np.float32)
    if points.size == 0:
        return np.zeros((2, 3), dtype=np.float32)
    return np.stack([points.min(axis=0), points.max(axis=0)]).astype(np.float32)


class FallbackError(Exception):
    """Base for this module's errors, mirroring ``atreeviewer.core.errors.AtreeError``.

    Production normalizes every message through ``single_line_ascii`` in
    ``AtreeError.__init__`` (core/errors.py:34-38), so an error string can never break
    the one line ASCII CLI envelope. That guarantee was missing here: a path with a
    non ASCII directory name reached ``err: AtreeIoError: no such file: ...`` intact.
    The subclass names stay ``AtreeFormatError`` and ``AtreeIoError`` because the CLI
    prints ``type(exc).__name__`` (controller.py:867), and the equivalence tests compare
    the reported refusal between the two readers.
    """

    def __init__(self, message):
        clean = _single_line_ascii(message)
        super().__init__(clean)
        self.message = clean


class AtreeFormatError(FallbackError):
    """Raised for a file that is not a readable container of the expected version."""


class AtreeIoError(FallbackError):
    """Raised for missing files and missing optional dependencies."""


#: Import time checks live below :func:`_single_line_ascii`, which this module's error
#: classes normalize their message through; running them here turned a layout failure into
#: ``NameError: name '_single_line_ascii' is not defined`` instead of the sentence that says
#: which offset drifted.


# -- text decoding ------------------------------------------------------------
#
# These three functions are spelled out again on purpose, like ARRAY_NAMES above.
# Importing them is not available by design: atreeviewer/core/__init__.py:9-16 runs
# "from .resource import AtreeResource" while the package is being imported, so in the
# only run this module serves -- the one where atreeviewer.core cannot be imported --
# atreeviewer.core.errors.single_line_ascii and core.container._material_name are
# unimportable too, even though errors.py itself needs nothing but the standard
# library. cache/probe_dev1_core_errors.log records that, and FallbackTextDecodingTest
# in tests/test_core_format.py pins both readers to the same verdict for the same bytes.


def _single_line_ascii(message) -> str:
    """Mirror of atreeviewer.core.errors.single_line_ascii (one line, ASCII only)."""
    out = []
    for ch in str(message):
        code = ord(ch)
        if ch in "\r\n\t":
            out.append(" ")
        elif 0x20 <= code <= 0x7E:
            out.append(ch)
    return " ".join("".join(out).split())


#: The module's own copy of the builder's ``static_assert`` pair, run now that the error
#: classes can actually build their message: the header tiling and the record widths are
#: re-derived here, so a layout that only ``core.container`` describes correctly stops being
#: invisible. A failure raises out of the import rather than out of a load, because an oracle
#: that cannot state its own layout cannot check anybody else's.
_assert_layout()
_assert_tables()
del _assert_layout, _assert_tables


def _material_name(raw: bytes, index: int) -> str:
    """One material blob entry, refused rather than laundered.

    Same rule as ``atreeviewer/core/container.py::_material_name``: strict UTF-8, then
    no control characters, and a printable non ASCII letter stays legal because it is
    asset data the UI displays. The ``decode("ascii", "replace")`` this used to call was
    wrong in both directions at once: it turned a corrupt continuation byte into U+FFFD
    instead of refusing it, and it turned a legal accent into U+FFFD instead of keeping
    it, so the oracle reported a name the file never held.
    """
    try:
        text = raw.decode("utf-8")
    except UnicodeDecodeError as exc:
        raise AtreeFormatError(
            "material %d name is not valid UTF-8: %s" % (index, _single_line_ascii(exc))
        ) from None
    control = [ch for ch in text if ord(ch) < 0x20 or ord(ch) == 0x7F]
    if control:
        raise AtreeFormatError(
            "material %d name contains control characters: %s"
            % (index, _single_line_ascii(repr(text)))
        )
    return text


def _decode_cstring(blob: bytes) -> str:
    """Mirror of ``atreeviewer/core/container.py::_decode_cstring`` for header fields.

    Production cuts a fixed width header field at the first NUL and passes the rest
    through :func:`_single_line_ascii`, which drops every byte outside printable ASCII, so
    a header string can never put a newline or a U+FFFD into the one line CLI envelope.
    The field is normalized rather than refused: an unusable value reads back as the empty
    string, which is what the summary says for an unset field either way. The 168 byte header
    of the format this reader takes is every byte numeric, so nothing in this module calls it
    any more; it stays because ``FallbackTextDecodingTest`` in ``tests/test_core_format.py``
    pins the two readers to one normalization, and it goes when that pin does.
    """
    end = blob.find(b"\x00")
    if end >= 0:
        blob = blob[:end]
    return _single_line_ascii(blob.decode("utf-8", "replace")) or ""


def _pydeps_candidates() -> List[str]:
    """Directories that may hold an unpacked pure wheel, contract section 7."""
    candidates: List[str] = []
    env = os.environ.get("ATREEVIEWER_PYDEPS")
    if env:
        for entry in env.split(os.pathsep):
            if entry:
                candidates.append(entry)
    path = os.path.dirname(os.path.abspath(__file__))
    for _ in range(10):
        candidates.append(os.path.join(path, "cache", "pydeps"))
        parent = os.path.dirname(path)
        if parent == path:
            break
        path = parent
    out: List[str] = []
    for candidate in candidates:
        if candidate not in out:
            out.append(candidate)
    return out


def _load_lz4():
    import sys

    try:
        import lz4.frame  # type: ignore

        return lz4.frame
    except ImportError:
        pass
    for candidate in _pydeps_candidates():
        if os.path.isdir(candidate) and candidate not in sys.path:
            sys.path.insert(0, candidate)
        try:
            import lz4.frame  # type: ignore

            return lz4.frame
        except ImportError:
            continue
    raise AtreeIoError("lz4 is required to read a compressed container, run pip install lz4")


def lz4_frame_length(blob: bytes) -> Optional[int]:
    """Where the container's LZ4 frame ends inside ``blob``, or None if it does not parse.

    The oracle's own copy of the walk. ``core.container.lz4_frame_length`` states the same
    format with ``int.from_bytes`` slices and one exit point; this one accumulates an offset
    through ``struct.unpack_from``, so when the two readers agree about a tail the agreement is
    evidence about the frame format rather than a shared helper. Both stop at the end mark of
    the first data frame, because ``lz4.frame.decompress`` -- the call both readers decode with
    -- reads one frame and no further: measured on a frame plus 256 filler bytes, and on two
    frames concatenated, it returned the first frame's content and never reported the rest.

    Layout: magic (4), FLG (1), BD (1), the optional Content Size (8) and Dictionary ID (4) that
    FLG announces, HC (1), then blocks of BlockSize (4, zero is the end mark, the high bit means
    stored uncompressed) plus data plus an optional block checksum, then an optional content
    checksum. Skippable frames (0x184D2A5n) ahead of the data frame are part of the stream, so
    the walk steps over them. None means the walk could not place the boundary, which the
    callers never read as a defect: refusing a stream the decoder accepted because this function
    cannot parse it would be the reader inventing a rule the format does not state.
    """
    total = len(blob)
    offset = 0
    while True:
        if total - offset < 4:
            return None
        magic = struct.unpack_from("<I", blob, offset)[0]
        if 0x184D2A50 <= magic <= 0x184D2A5F:
            if total - offset < 8:
                return None
            data_length = struct.unpack_from("<I", blob, offset + 4)[0]
            if total - offset - 8 < data_length:
                return None
            offset += 8 + data_length
            continue
        if magic < 0x184D2204 or magic > 0x184D220F:
            return None
        if total - offset < 7:
            return None
        flags = blob[offset + 4]
        if (flags & 0xC0) != 0x40:                      # frame version must be 01
            return None
        body = 7                                        # magic, FLG, BD, HC
        body += 8 if flags & 0x08 else 0                # Content Size
        body += 4 if flags & 0x02 else 0                # Dictionary ID
        tail_cksum = 4 if flags & 0x04 else 0           # Content Checksum
        block_cksum = 4 if flags & 0x10 else 0          # Block Checksum
        offset += body
        while True:
            if total - offset < 4:
                return None
            word = struct.unpack_from("<I", blob, offset)[0]
            offset += 4
            if word == 0:
                offset += tail_cksum
                break
            offset += (word & 0x7FFF_FFFF) + block_cksum
            if offset > total:
                return None
        if offset > total:
            return None
        return offset


class FallbackGeometry(object):
    """Mirror of the contract section 3 Geometry dataclass."""

    #: Every field ``core.model.Geometry`` carries. A name outside this list is a typo in a
    #: caller, and a caller that spells a field wrongly used to have it dropped without a
    #: word: ``_decode_voxels`` passed ``block_max`` for a cycle while nothing read it, so the
    #: brick box the file stores was invisible to the render layer and brick granularity had
    #: no answer at all.
    FIELDS = (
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
        "voxel_ndf",
        "bounds",
        "brick_counts",
        "voxel_brick_index",
        "brick_origin",
        "brick_extent",
    )

    def __init__(self, **kwargs) -> None:
        unknown = sorted(str(key) for key in kwargs if key not in self.FIELDS)
        if unknown:
            raise AtreeFormatError(
                "unknown geometry field %s, this mirror holds: %s"
                % (", ".join(repr(name) for name in unknown), ", ".join(self.FIELDS))
            )
        self.representation_index = int(kwargs.get("representation_index", 0))
        self.kind = str(kwargs.get("kind", "mesh"))
        self.space = str(kwargs.get("space", "local"))
        self.lod_error = float(kwargs.get("lod_error", 0.0))
        self.positions = kwargs.get("positions", np.zeros((0, 3), dtype=np.float32))
        self.indices = kwargs.get("indices", np.zeros(0, dtype=np.uint32))
        self.normals = kwargs.get("normals", np.zeros((0, 3), dtype=np.float32))
        self.tangents = kwargs.get("tangents", None)
        self.colors = kwargs.get("colors", None)
        self.uv_sets = list(kwargs.get("uv_sets", []))
        self.element_material = kwargs.get("element_material", np.zeros(0, dtype=np.uint32))
        self.voxel_size = float(kwargs.get("voxel_size", 0.0))
        self.voxel_ndf = int(bool(kwargs.get("voxel_ndf", 0)))
        self.bounds = kwargs.get("bounds", np.zeros((2, 3), dtype=np.float32))
        # The four brick rows, in the dtypes ``Geometry`` declares them in, so a renderer that
        # groups voxels by brick gets the same answer from either reader. ``voxel_size`` is
        # ``lod_error`` for a voxel representation and 0 for a mesh, the same identity the core
        # reader writes and FORMAT.md 4 now states: the container stores no independent pitch.
        self.brick_counts = kwargs.get("brick_counts", np.zeros(0, dtype=np.int32))
        self.voxel_brick_index = kwargs.get("voxel_brick_index", np.zeros(0, dtype=np.int64))
        self.brick_origin = kwargs.get("brick_origin", np.zeros((0, 3), dtype=np.int32))
        self.brick_extent = kwargs.get("brick_extent", np.zeros((0, 3), dtype=np.int32))

    def vertex_count(self) -> int:
        return int(self.positions.shape[0])

    def as_dict(self) -> Dict[str, object]:
        return {
            "representation": self.representation_index,
            "kind": self.kind,
            "space": self.space,
            "lod_error": self.lod_error,
            "verts": self.vertex_count(),
            "tris": int(self.indices.size // 3),
            "voxel_size": self.voxel_size,
            "has_tangents": self.tangents is not None,
            "has_colors": self.colors is not None,
            "uv_sets": len(self.uv_sets),
            # A voxel representation's brick rows are part of what it is, and the CLI's ``geom``
            # output is the only place a reader disagreement about them can show up.
            "bricks": int(np.asarray(self.brick_counts).shape[0]),
            "bounds": [[float(v) for v in self.bounds[0]], [float(v) for v in self.bounds[1]]],
        }


class FallbackResource(object):
    """Minimal reader exposing the subset of section 3 that the CLI needs."""

    def __init__(self, path: str) -> None:
        self.path = os.path.abspath(path)
        if not os.path.isfile(self.path):
            raise AtreeIoError("no such file: %s" % self.path.replace("\\", "/"))
        with open(self.path, "rb") as handle:
            blob = handle.read()
        self._parse(blob)

    @classmethod
    def load(cls, path: str) -> "FallbackResource":
        return cls(path)

    # -- container ------------------------------------------------------------

    def _parse(self, blob: bytes) -> None:
        """The two parse stages in the order both readers refuse in.

        ``_parse_header`` then ``_parse_payload``, which is the only place that order is
        stated. ``core.container`` splits the same work between ``parse_header`` and
        ``decompress_payload``, and it names the file for a header refusal and leaves the
        payload and tree stages to report the rule sentence alone; its callers assert both
        halves of that split, so this mirrors it. The file name is a path fact, so it is
        attached only when this resource was opened from a path: a caller that hands a
        mutated blob straight to the mirror (the header symmetry test) gets the bare
        sentence, exactly what ``core.container.parse_header`` raises for the same bytes.
        """
        try:
            self._parse_header(blob)
        except AtreeFormatError as exc:
            name = getattr(self, "path", None)
            if name is None:
                raise
            raise AtreeFormatError("%s: %s" % (os.path.basename(name), exc)) from None
        self._parse_payload(blob)

    def _parse_header(self, blob: bytes) -> None:
        if len(blob) < HEADER_SIZE:
            raise AtreeFormatError(
                "file is too short to hold a %d byte ATRE header (%d bytes)"
                % (HEADER_SIZE, len(blob))
            )
        header = blob[:HEADER_SIZE]
        if header[0:4] != MAGIC:
            raise AtreeFormatError(
                "not an Assembly Tree file: magic is %r, expected %r" % (header[0:4], MAGIC)
            )
        for name, code, offset in HEADER_SCALARS:
            setattr(self, name, struct.unpack_from(code, header, offset)[0])
        self.container_version = int(self.container_version)
        self.format_version = int(self.format_version)
        self.flags = int(self.flags)
        self.payload_size = int(self.payload_size)
        self.voxel_materials_mask = int(self.voxel_materials_mask)
        self.num_rays = int(self.num_rays)
        self.ray_backup = float(self.ray_backup)
        self.separable = int(self.separable)
        # The builder's distribution switch. The core reader has always parsed it and
        # the voxel normal rules are the first thing to ask what it says: a representation
        # whose asset left it clear stores coverage in the colour A lane, not the
        # anisotropy, and a reader that assumed the distribution would veto a plane
        # the geometry earned on the strength of a byte that means something else.
        self.voxel_ndf = int(self.voxel_ndf)
        self.voxel_opacity = int(self.voxel_opacity)
        self.normal_precision = int(self.normal_precision)
        self.normal_bits = int(self.normal_bits)
        self.uv_bits = int(self.uv_bits)
        self.num_tex_coords = int(self.num_tex_coords)
        self.num_materials = int(self.num_materials)
        # The gate every other rule in this file depends on. A container of another format
        # version shares these offsets with nothing this reader knows, and reading one with
        # them would answer with numbers off the wrong bytes rather than an error, so the
        # version is refused by name before a single payload field is interpreted. The message
        # quotes both numbers the way ``core.container.Header.validate`` does.
        if self.container_version != CONTAINER_VERSION:
            raise AtreeFormatError(
                "container version %d is not supported, expected %d"
                % (self.container_version, CONTAINER_VERSION)
            )
        if self.format_version not in SUPPORTED_FORMAT_VERSIONS:
            # One wording with ``core.container``'s header validation, so a stale asset
            # reports the same sentence whichever reader the CLI ended up with: the number the
            # file carries and the set this build reads, spelled without Python list syntax.
            raise AtreeFormatError(
                "format version %d is not supported, this build reads format %s"
                % (self.format_version, "/".join(str(v) for v in SUPPORTED_FORMAT_VERSIONS))
            )
        # ``core.container`` refuses a container whose undefined bits are set, and this
        # reader used to treat any bit pattern with bit 0 clear as "uncompressed". A flag
        # this file has no meaning for is a format this file has not read, so guessing that
        # the rest of the bytes are the layout it knows would put an unread container's
        # numbers on the screen instead of naming the bits.
        if self.flags & ~FLAG_KNOWN_BITS:
            raise AtreeFormatError(
                "unknown container flag bits 0x%x set, only 0x%x is defined"
                % (self.flags & ~FLAG_KNOWN_BITS, FLAG_COMPRESSED)
            )
        # All three field rules run together, before any byte of the payload is read, so
        # the refusal names the header rather than the first decode that tripped over it.
        # Same reasons ``core.container.Header.validate`` gives: the octahedral pair is two
        # u8 lanes and a UV pair is two u16, so a header claiming a wider quantum decodes to
        # plausible looking vectors and coordinates that are simply the wrong numbers, and the
        # uv slots are sliced out of a fixed stride a fifth set has no room in (10.71).
        if self.normal_bits != NORMAL_BITS_STORED:
            raise AtreeFormatError(
                "normal_bits %d is not supported: the attribute record stores the "
                "octahedral pair as two 8 bit lanes, and shipped assets write %d"
                % (self.normal_bits, NORMAL_BITS_STORED)
            )
        if self.uv_bits != UV_BITS_STORED:
            raise AtreeFormatError(
                "only %d bit UV quantization is supported, got %d"
                % (UV_BITS_STORED, self.uv_bits)
            )
        if self.num_tex_coords > MAX_TEX_COORDS:
            raise AtreeFormatError(
                "num_tex_coords %d out of range 0..%d" % (self.num_tex_coords, MAX_TEX_COORDS)
            )
        self.has_tangents = int(self.has_tangents) != 0
        self.has_vertex_colors = int(self.has_vertex_colors) != 0
        for name, code, offset in HEADER_VECTORS:
            setattr(self, name, np.array(struct.unpack_from(code, header, offset), dtype=np.float32))
        # ``core.container`` calls these mesh_bounds_min / mesh_bounds_max / mesh_sphere and
        # the resource exposes them as bounds_min / bounds_max / lod_sphere; the oracle keeps
        # the resource names, which is what the CLI and the parity test read.
        self.bounds_min = self.mesh_bounds_min
        self.bounds_max = self.mesh_bounds_max
        self.lod_sphere = self.mesh_sphere
        counts = [int(c) for c in struct.unpack_from("<%dI" % MAX_ARRAYS, header, COUNTS_OFFSET)]
        self.counts = dict(zip(ARRAY_NAMES, counts))
        # Both material limits are the core reader's, for the core reader's reasons: a
        # name count the byte blob cannot hold walks off the end of it into the next array,
        # and a blob of no plausible size is a corrupt field rather than a library of names.
        if self.num_materials > counts[0]:
            raise AtreeFormatError(
                "num_materials %d exceeds the %d byte material name blob"
                % (self.num_materials, counts[0])
            )
        if counts[0] > MAX_MATERIAL_NAME_BLOB:
            raise AtreeFormatError("material name blob is implausibly large")
        expected = sum(c * e for c, e in zip(counts, ELEMENT_SIZES))
        if expected != self.payload_size:
            # Word for word the contract 9.1.3 sentence, which is also what
            # ``core.container`` now raises: no offset may be inserted into it. The offsets of
            # the two disagreeing fields are ``HEADER_TILING`` here and ``DOCUMENTED_OFFSETS``
            # there, both checked at import, and docs/FORMAT.md 2 states them. ``expected`` is
            # the whole table total, which is what the sentence says the table needs; it equals a
            # single element size only when the table names one element, and the round-3 corpus
            # run recomputed it from the header bytes with ``synth_atree.ELEMENT_SIZES`` on every
            # asset that prints the line.
            raise AtreeFormatError(
                "payload_size %d bytes does not match the array table, which needs "
                "%d bytes" % (self.payload_size, expected)
            )
        self._array_counts = counts

    def _parse_payload(self, blob: bytes) -> None:
        """The stages whose refusal sentences carry no file name, on either reader."""
        counts = self._array_counts
        raw = blob[HEADER_SIZE:]
        if self.flags & FLAG_COMPRESSED:
            stream = raw
            lz4 = _load_lz4()
            try:
                raw = lz4.decompress(raw)
            except Exception as exc:
                # ``core.container.decompress_payload`` turns the frame error into a format
                # error naming the source; letting it escape as an lz4 exception would make
                # the two readers report different classes for the same corrupt file.
                raise AtreeFormatError(
                    "lz4 payload decode failed for %s: %s"
                    % (getattr(self, "path", None) or "stream", _single_line_ascii(exc))
                ) from None
        if len(raw) < self.payload_size:
            raise AtreeFormatError(
                "payload holds %d bytes, header promises %d bytes"
                % (len(raw), self.payload_size)
            )
        # The builder's last act before it reads the arrays is
        # ``FALCOR_CHECK(cursor == payload.data() + payload.size(), "... has trailing payload
        # data.")``, so a payload longer than the array table is a file the encoder rejects.
        # Slicing to ``payload_size`` and staying silent read such a file as a good one, which
        # is the one case where an unread tail means the writer knew a layout this reader does
        # not. Same sentence and same position as ``core.container.decompress_payload``.
        if len(raw) > self.payload_size:
            raise AtreeFormatError(
                "payload holds %d bytes, header promises %d bytes: %d trailing bytes past the "
                "array table"
                % (len(raw), self.payload_size, len(raw) - self.payload_size)
            )
        if self.flags & FLAG_COMPRESSED:
            # Same ruling as ``core.container.decompress_payload``, in its own words here: those
            # two checks cannot see a tail on this path because ``payload_size`` promises the
            # *uncompressed* size, the frame is smaller than that, and ``lz4.frame.decompress``
            # stops at the end mark without telling anyone how many input bytes it read. Bytes
            # after the frame are therefore bytes the container never read, and the format gives
            # them no meaning -- the builder writes its header plus one frame and the encoder's
            # own last check is the array table against ``payload_size``, never the file length.
            # Accepting them would let one defect answer twice: the raw sibling of the same
            # fixture fault is refused, so a loader that ignores them on the compressed path
            # reports a tree from a container the other reader rejects.
            frame_end = lz4_frame_length(stream)
            if frame_end is not None and frame_end < len(stream):
                raise AtreeFormatError(
                    "compressed stream holds %d bytes, its frame ends at %d: %d trailing bytes "
                    "past the array table"
                    % (len(stream), frame_end, len(stream) - frame_end)
                )
        self._payload = raw[: self.payload_size]
        views: Dict[str, Tuple[int, int]] = {}
        cursor = 0
        for name, count, size in zip(ARRAY_NAMES, counts, ELEMENT_SIZES):
            views[name] = (cursor, count)
            cursor += count * size
        self._views = views
        # 168 byte header and no payload pad: the four unread bytes are inside the header, so
        # a reader that skipped past the count block into them would start the payload late.
        self.material_names = self._read_material_names(raw, views["material_names"][0], counts[0], self.num_materials)
        self._check_hierarchy()

    @property
    def compressed(self) -> bool:
        return (self.flags & FLAG_COMPRESSED) != 0

    @property
    def attribute_stride(self) -> int:
        """Bytes per record of the one shared attribute stream: normal, optional tangent,
        color, UVs.

        ``Resources::getAttributeStride`` in the builder. The color term is unconditional:
        ``appendColor`` runs for every record of either kind, so a header that reports no vertex
        colors still pays four bytes per vertex for the field, which is why the shipped tiers
        read 12 here with ``ntc=1``, ``tan=0`` and ``vc=0``.
        """
        return 4 + (4 if self.has_tangents else 0) + 4 + 4 * self.num_tex_coords

    def _slice(self, name: str) -> np.ndarray:
        offset, count = self._views[name]
        return self._payload[offset : offset + count * ELEMENT_SIZES[ARRAY_NAMES.index(name)]]

    @staticmethod
    def _read_material_names(payload: bytes, offset: int, size: int, count: int) -> List[str]:
        """The NUL terminated names of the material blob, padded to a multiple of 4.

        ``core.container.split_material_names`` is the production twin. The name count cannot
        disagree with the header here the way ``AtreeResource.load`` checks, because this loop
        runs exactly ``count`` times; what it can do is run out of blob, which is the refusal
        that carries the index -- the parity tests compare the two readers' strings.
        """
        blob = payload[offset : offset + size]
        names: List[str] = []
        position = 0
        for index in range(count):
            end = blob.find(b"\x00", position)
            if end < 0:
                raise AtreeFormatError(
                    "material table is truncated: name %d has no NUL terminator" % index
                )
            names.append(_material_name(blob[position:end], index))
            position = end + 1
        return names

    def _array(self, name: str, dtype: np.dtype) -> np.ndarray:
        raw = self._slice(name)
        if not raw:
            return np.zeros(0, dtype=dtype)
        return np.frombuffer(raw, dtype=dtype)

    @property
    def instances(self) -> np.ndarray:
        return self._array("instances", INSTANCE_DTYPE)

    @property
    def nodes(self) -> np.ndarray:
        return self._array("nodes", NODE_DTYPE)

    @property
    def representation_rows(self) -> np.ndarray:
        return self._array("representations", REPRESENTATION_DTYPE)

    @property
    def material_ranges(self) -> np.ndarray:
        return self._array("material_ranges", MATERIAL_RANGE_DTYPE)

    @property
    def decode_infos(self) -> np.ndarray:
        return self._array("decode_infos", DECODE_INFO_DTYPE)

    @property
    def voxel_representation_indices(self) -> np.ndarray:
        return self._array("voxel_representation_indices", np.dtype("<u4"))

    @property
    def mesh_positions(self) -> np.ndarray:
        return self._array("mesh_positions", np.dtype("<f4")).reshape(-1, 3)

    @property
    def mesh_indices(self) -> np.ndarray:
        return self._array("mesh_indices", np.dtype("<u4"))

    @property
    def bricks(self) -> np.ndarray:
        return self._array("bricks", BRICK_DTYPE)

    @property
    def attributes(self) -> np.ndarray:
        """The one byte stream the mesh vertices and the voxels share.

        Format 5's eleventh array: a row's ``attribute_offset`` is a byte position in this blob
        for either kind, so a decode finds one base rather than the two it used to keep.
        """
        return self._array("attributes", np.dtype("u1"))

    def _lod_error_byte(self, representation: int) -> int:
        """Payload byte of one representation's ``lod_error`` field.

        ``core.container.REPRESENTATION_LOD_ERROR_OFFSET`` derives the same number from its
        own copy of the record; the LOD step refusal quotes it because the caller cannot
        point a hex editor at a row number.
        """
        base = int(self._views["representations"][0])
        return (
            base
            + representation * int(REPRESENTATION_DTYPE.itemsize)
            + int(REPRESENTATION_DTYPE.fields["lod_error"][1])
        )

    def _check_tree_shape(self, nodes: np.ndarray) -> None:
        """Tree stages 1 and 2: child fields, then reachability from the root.

        Same rules, same texts and same order as ``core.container.validate_tree``, which is
        the production half of this pair: stage 1 says the child columns agree with what
        ``is_leaf`` calls the row, stage 2 says the edges spell one pre-order tree.
        """
        total = int(nodes.shape[0])
        if total == 0:
            return
        child0 = nodes["child0"]
        child1 = nodes["child1"]
        for index in range(total):
            first = int(child0[index])
            second = int(child1[index])
            if first == INVALID_INDEX:
                if second != INVALID_INDEX:
                    raise AtreeFormatError(
                        "node %d clears child0 but names child1 %d, so it is neither a leaf "
                        "nor a branch" % (index, second)
                    )
                continue
            if first >= total:
                raise AtreeFormatError(
                    "node %d references child0 %d, past the node count %d"
                    % (index, first, total)
                )
            if first != index + 1:
                raise AtreeFormatError(
                    "node %d starts its first subtree at %d, pre-order continuity puts it at %d"
                    % (index, first, index + 1)
                )
            if second == INVALID_INDEX:
                continue
            if second >= total:
                raise AtreeFormatError(
                    "node %d references child1 %d, past the node count %d"
                    % (index, second, total)
                )
            if second <= first:
                raise AtreeFormatError(
                    "node %d puts child1 at %d, which is not after its child0 subtree at %d"
                    % (index, second, first)
                )
        # Both edges point forward, so one ascending pass is the pre-order walk: an index the
        # walk never lands on is a subtree the tree never enters, and a count above one is a
        # subtree two parents share. ``mip_level`` and the bounds columns cannot say this;
        # only the edge set can, and the reader needs it before any owner lookup, because
        # every owner table built below is indexed by node id.
        reached = [0] * total
        reached[0] = 1
        for index in range(total):
            seen = reached[index]
            if seen == 0:
                raise AtreeFormatError(
                    "node %d is not reachable from the root, the node table is not one "
                    "pre-order tree" % index
                )
            if seen > 1:
                raise AtreeFormatError(
                    "node %d is referenced twice, the node table shares a subtree" % index
                )
            first = int(child0[index])
            if first != INVALID_INDEX:
                reached[first] += 1
            second = int(child1[index])
            if second != INVALID_INDEX:
                reached[second] += 1

    def _check_voxel_spans(self, nodes: np.ndarray) -> None:
        """Tree stages 3 and 4: span bounds against the array length, then the LOD step.

        The container writes a node's voxel levels fine to coarse, so ``lod_error`` may stay level
        along a span but may never fall: a fall means two rows of one span came from two
        different orderings, and the stored position is what the LOD number in
        :meth:`representations` reports, so no reader may recover those LOD indices afterwards.

        The level step is therefore ordinary data, which is why the test below refuses ``<`` and
        not ``<=``: contract 10.82 rules a tie legal rather than corrupt. Measured on the four
        shipped tiers as they stand -- 2367 + 1579 + 1240 + 296 = 5482 nodes, every one of them
        with a span, 1181 + 787 + 618 + 146 of them multi level -- the walk finds no step that
        falls and, in this bake, none that ties either, so the lenient half of the rule is a
        ruling and not an observation. ``py tools/_ladder_scan.py --gate`` walks the same spans
        through both readers.
        """
        total = int(nodes.shape[0])
        if total == 0:
            return
        table = self.voxel_representation_indices
        size = int(table.shape[0])
        offsets = nodes["voxel_index_offset"]
        counts = nodes["voxel_index_count"]
        lod_column = self.representation_rows["lod_error"]
        rep_total = int(lod_column.shape[0])
        for index in range(total):
            count = int(counts[index])
            if count <= 0:
                continue
            start = int(offsets[index])
            if start < 0 or start + count > size:
                raise AtreeFormatError(
                    "node %d voxel range [%d, %d) is outside the voxel representation index "
                    "array (%d entries)" % (index, start, start + count, size)
                )
            previous_error = None
            for entry in range(count):
                representation = int(table[start + entry])
                if representation < 0 or representation >= rep_total:
                    # Stage 5 owns that refusal, and this reader will not read a row that does
                    # not exist to compare its error with.
                    previous_error = None
                    continue
                value = float(lod_column[representation])
                if previous_error is not None and value < previous_error:
                    raise AtreeFormatError(
                        "node %d voxel span is not stored fine to coarse: lod_error %g then %g "
                        "at representation %d, payload byte %d"
                        % (index, previous_error, value, representation, self._lod_error_byte(representation))
                    )
                previous_error = value

    def _check_hierarchy(self) -> None:
        """Refuse the structural contradictions and build the owner tables.

        The stages run in one order in this file and in ``core.container``, because
        ``tests/test_core_format.py`` compares the two readers' reported refusals against each
        other and a file that breaks two rules has to be reported by the same rule twice:

        1. child fields against leaf-ness, and every named child inside the node table
           (:meth:`_check_tree_shape`, ``core.container.validate_tree``);
        2. the edges spell one pre-order tree, root first, every node reached once;
        3. a node's voxel span fits the index array it indexes
           (:meth:`_check_voxel_spans`);
        4. ``lod_error`` never falls along one span, and a tie there is legal (contract 10.82);
        5. the reference pass: a representation naming a decode info row that does not exist, a
           node naming an instance or a mesh representation past its table, a span naming a
           representation past the representation table, and a representation claimed by both a
           leaf and an internal node, which has two transforms.

        All five are now ``core.container.validate_tree``'s too, with the same texts in the same
        order: a container that states a contradiction is refused on open, not when a caller
        happens to ask about the row that lies. What still differs is the mechanism, and that is
        the point of the pair. This oracle walks the rows in Python, in the order the rules above
        are asked; the production reader reaches the same answer with numpy table scans and a
        ``(node, slot)`` comparison that reproduces this walk's precedence. A disagreement about
        what the tables are *supposed* to satisfy, or about which rule speaks first, therefore
        shows up as two different verdicts on the same bytes rather than as one vectorized
        expression copied twice.

        The span entry bounds and the shared claim are the two the production reader used to
        leave to ``core.model.HierarchyIndex``, which still states both sentences for the trees
        it is handed in memory; the instance and mesh id checks are the two places both readers
        are stricter than the display layer, which only ever looks at the owner columns of a
        leaf: a row the display layer ignores is still a contradiction the file states, and a
        degraded reader that stays silent about it cannot be the check the migration is measured
        against. Measured on the fixture corpus instead of assumed: of the 84 assets
        ``synth_assets.self_check`` writes, 6 fire these two rules -- the four the writer itself
        calls illegal (``space_claim_conflict``, ``vci_entry_out_of_range``) and the two shape
        probes whose double claim ``HierarchyIndex._fill_voxel_space`` refuses with the same
        sentence even when this walk is switched off. No shipped asset fires either rule, so
        neither is a refusal the product did not already make; moving it here only makes it
        happen at open, in both readers, at the same byte.
        """
        nodes = self.nodes
        self._check_tree_shape(nodes)
        self._check_voxel_spans(nodes)
        representation_rows = self.representation_rows
        rows = int(self.decode_infos.shape[0])
        for index in range(int(representation_rows.shape[0])):
            info = int(representation_rows[index]["decode_info_index"])
            if info >= rows:
                raise AtreeFormatError(
                    "representation %d references decode info %d, past the decode info count %d"
                    % (index, info, rows)
                )
        total_nodes = int(nodes.shape[0])
        total_reps = int(representation_rows.shape[0])
        total_instances = int(self.instances.shape[0])
        table = self.voxel_representation_indices
        space: Dict[int, str] = {}
        owner_instance: Dict[int, int] = {}
        owner_node: Dict[int, int] = {}

        def claim(representation: int, value: str, node: int) -> None:
            seen = space.get(representation)
            if seen is None:
                space[representation] = value
                owner_node[representation] = node
                return
            if seen != value:
                raise AtreeFormatError(
                    "representation %d is claimed by both a leaf and an internal node, "
                    "so its space is ambiguous" % representation
                )

        # Ascending node order with first writer winning is how production keeps the
        # lowest numbered owner of a mesh representation shared by several instances: it walks
        # the leaf rows in reverse and overwrites, which lands on the same row.
        for index in range(total_nodes):
            row = nodes[index]
            leaf = int(row["child0"]) == INVALID_INDEX
            mesh = int(row["mesh_representation_index"])
            instance = int(row["instance_index"])
            if instance != INVALID_INDEX and not 0 <= instance < total_instances:
                raise AtreeFormatError(
                    "node %d references instance %d, past the instance count %d"
                    % (index, instance, total_instances)
                )
            if mesh != INVALID_INDEX:
                if not 0 <= mesh < total_reps:
                    raise AtreeFormatError(
                        "node %d references mesh representation %d, past the representation count %d"
                        % (index, mesh, total_reps)
                    )
                if leaf:
                    if mesh not in space:
                        owner_instance[mesh] = instance if instance != INVALID_INDEX else -1
                    claim(mesh, "local", index)
                # A mesh named by an internal node claims no space: local space is what a
                # leaf owns, and production's leaf walk is the only writer of a mesh row's
                # space and owning instance. Answering the retired spelling here would state a space the
                # file does not, so the representation keeps the unreferenced verdict and
                # ``representation_space`` refuses it the same way ``space_name`` does.
            count = int(row["voxel_index_count"])
            if count <= 0:
                continue
            # The span bounds are stage 3's, so the walk below can index the table directly.
            start = int(row["voxel_index_offset"])
            value = "local" if leaf else "assembly"
            for entry in range(count):
                representation = int(table[start + entry])
                if representation >= total_reps:
                    raise AtreeFormatError(
                        "node %d references voxel representation %d, past the representation count %d"
                        % (index, representation, total_reps)
                    )
                claim(representation, value, index)
        self._representation_space_map = space
        self._representation_owner_instance = owner_instance
        self._representation_owner_node = owner_node

    # -- hierarchy ------------------------------------------------------------

    def node_count(self) -> int:
        return int(self.nodes.shape[0])

    def representation_count(self) -> int:
        return int(self.representation_rows.shape[0])

    def instance_count(self) -> int:
        return int(self.instances.shape[0])

    def _check_node(self, node: int) -> int:
        index = int(node)
        if index < 0 or index >= self.node_count():
            raise AtreeFormatError(
                "node index %d out of range 0..%d" % (index, self.node_count() - 1)
            )
        return index

    def _check_representation(self, representation: int) -> int:
        """A representation row number, refused in both directions.

        A structured array reads a negative index off the far end of the table, which hands
        the caller another representation's record instead of an error.
        """
        index = int(representation)
        if index < 0 or index >= self.representation_count():
            raise AtreeFormatError(
                "representation index %d out of range 0..%d" % (index, self.representation_count() - 1)
            )
        return index

    def is_leaf(self, node: int) -> bool:
        # ``core.model.HierarchyIndex.leaf_mask`` is ``child0 == INVALID``, not the pair:
        # a node with one child clears child1 and keeps child0, and reading the pair as the
        # test made this oracle call a single child node a leaf, which is a different tree.
        return int(self.nodes[self._check_node(node)]["child0"]) == INVALID_INDEX

    def node_children(self, node: int) -> List[int]:
        row = self.nodes[self._check_node(node)]
        out = []
        for field in ("child0", "child1"):
            value = int(row[field])
            if value != INVALID_INDEX:
                out.append(value)
        return out

    def node_instance(self, node: int) -> Optional[int]:
        value = int(self.nodes[self._check_node(node)]["instance_index"])
        return None if value == INVALID_INDEX else value

    def node_mesh_representation(self, node: int) -> Optional[int]:
        value = int(self.nodes[self._check_node(node)]["mesh_representation_index"])
        return None if value == INVALID_INDEX else value

    def node_voxel_representations(self, node: int) -> List[int]:
        """The node's voxel levels in **stored** order, which the container writes fine to coarse.

        It is also the display order: :meth:`representations` emits this span unchanged and
        appends the node's mesh after it. The span itself is refused rather than clipped, the
        same way ``_check_hierarchy`` refuses it across the whole table, because a shortened
        level list reads as an asset that had fewer levels (10.71).
        """
        index = self._check_node(node)
        row = self.nodes[index]
        start = int(row["voxel_index_offset"])
        count = int(row["voxel_index_count"])
        if count <= 0:
            return []
        table = self.voxel_representation_indices
        size = int(table.shape[0])
        if start < 0 or start + count > size:
            raise AtreeFormatError(
                "node %d voxel range [%d, %d) is outside the voxel representation index "
                "array (%d entries)" % (index, start, start + count, size)
            )
        return [int(v) for v in table[start : start + count]]

    def node_transform(self, node: int) -> np.ndarray:
        instance = self.node_instance(node)
        out = np.eye(4, dtype=np.float32)
        if instance is None:
            return out
        rows = self.instances[int(instance)]["transform"]
        out[:3, :] = np.asarray(rows, dtype=np.float32)
        out[3, :] = np.array([0.0, 0.0, 0.0, 1.0], dtype=np.float32)
        return out

    def representation_owner_instance(self, representation: int) -> Optional[int]:
        """The instance of the leaf that owns ``representation`` as its mesh, else ``None``.

        ``PackedInstance`` is a transform and a max scale and nothing else, so an owning placement
        is the only ownership the container still states: a voxel level belongs to its node's
        space, not to a source surface, and the production answer is ``mesh_owner_instance``,
        which is set for mesh representations alone. Matching that is the point; the old scan that
        also answered for a leaf's voxel representations was a second, different rule.
        """
        index = self._check_representation(representation)
        owner = int(self._representation_owner_instance.get(index, -1))
        return None if owner < 0 else owner

    def representation_owner_node(self, representation: int) -> Optional[int]:
        """The lowest numbered node that references ``representation``, or ``None``.

        Production's ``representation_owner_node``, which ``representation_summary`` reports as
        ``owner_node``. A representation no node references has no owner and is refused by
        :meth:`representation_space` long before this is asked about it.
        """
        index = self._check_representation(representation)
        return self._representation_owner_node.get(index)

    def representation_space(self, representation: int) -> str:
        index = self._check_representation(representation)
        value = self._representation_space_map.get(index)
        if value is None:
            raise AtreeFormatError(
                "representation %d is not referenced by any node, so its space is unknown" % index
            )
        return value

    def is_voxel_representation(self, representation: int) -> bool:
        # ``PackedRepresentation::type`` is an ordinary enum, not a bit field: a row is a voxel
        # representation when it says so, and nothing here masks the column to find out.
        return (
            int(self.representation_rows[self._check_representation(representation)]["type"])
            == REPRESENTATION_TYPE_VOXEL
        )

    def representations(self, node: int) -> List[Dict[str, object]]:
        """The node's representations in the order the container stores them, then its mesh.

        The container writes a node's ``voxel_representation_indices`` span **fine to coarse**, so
        entry 0 is LOD 0, the finest voxel level, and the largest error is last. This reader is
        the independent reimplementation of that stored order, so it walks the span as it is and
        never sorts it, exactly as ``core.model.HierarchyIndex.representations`` does: the LOD
        number in the label is the stored position, and two levels may share a ``lod_error``, so
        no sort of the errors can recover which row was which. A sort here used to label the
        coarsest level LOD 0, which made this reader and production disagree on most of a tier's
        nodes and inverted the meaning of ``pick <label>`` for every asset.

        A leaf that owns a mesh gets that mesh appended after every voxel level, so the list is
        not monotonic in detail: the mesh row is exact, its error is ``0.0`` and it still sits at
        the end. Callers that want an end of the ladder take it by value, never by place.
        """
        index = self._check_node(node)
        out: List[Dict[str, object]] = []
        levels = self.node_voxel_representations(index)
        table = self.representation_rows
        # The two label literals below are two of the three places the published label is
        # spelled (the third is ``ui/facade.py``), and they are kept byte equal by
        # tests/test_refusal_surfaces.py, which reads this function's own source: change one
        # of them and that case goes red before the outward copy gate does, because the
        # freeze only proves the string set, not that three sites agree on one member of it.
        for lod_index, representation in enumerate(levels):
            representation = int(representation)
            lod = float(table[representation]["lod_error"])
            out.append(
                {
                    "node": index,
                    "representation_index": representation,
                    "kind": "voxel",
                    "lod_error": lod,
                    "is_voxel": True,
                    "label": "node %d voxel LOD %d (%.4f)" % (index, lod_index, lod),
                }
            )
        mesh = int(self.nodes[index]["mesh_representation_index"])
        if mesh != INVALID_INDEX and 0 <= mesh < self.representation_count():
            out.append(
                {
                    "node": index,
                    "representation_index": mesh,
                    "kind": "mesh",
                    "lod_error": 0.0,
                    "is_voxel": False,
                    "label": "node %d mesh (%d tris)" % (index, int(table[mesh]["num_tris"])),
                }
            )
        return out

    def _element_count(self, representation: int, row: np.void) -> int:
        """How many elements ``representation`` owns a material range for: triangles or bricks."""
        if self.is_voxel_representation(representation):
            return int(row["num_bricks"])
        return int(row["num_tris"])

    def _material_ranges_of(self, representation: int, row: np.void) -> np.ndarray:
        """The representation's own slice of the range table, refused before it is read.

        ``core.resource.AtreeResource._material_ranges_of`` refuses it because numpy clips an
        over running slice, so the tiling check below would report a representation that "does not
        cover its elements" when the range table is what actually lies. The oracle keeps the
        same refusal for the same reason, and the same message because the parity tests
        compare the two readers' reported refusals against each other.
        """
        table = self.material_ranges
        first = int(row["first_material_range"])
        count = int(row["num_material_ranges"])
        stored = int(table.shape[0])
        if first < 0 or first + count > stored:
            raise AtreeFormatError(
                "representation %d material ranges [%d, %d) exceed the %d stored ranges"
                % (representation, first, first + count, stored)
            )
        return table[first : first + count]

    def _expand_material_ranges(self, ranges: np.ndarray, element_count: int) -> np.ndarray:
        """One uint32 material id per element, from ranges that have to tile the count exactly.

        The independent restatement of ``core.decode.element_material_from_ranges``. The
        element numbering is representation local: ``first_element`` counts from this representation's first
        triangle or brick, which is why a shared range table can only be read through
        :meth:`_material_ranges_of`. A representation with no ranges at all is the builder's way of
        saying "one material, unstated", so it yields zeros rather than a refusal; a representation
        that states ranges has to state all of them.
        """
        total = max(int(element_count), 0)
        out = np.zeros(total, dtype=np.uint32)
        if total == 0 or ranges.shape[0] == 0:
            return out
        cursor = 0
        for entry in ranges:
            first = int(entry["first_element"])
            count = int(entry["num_elements"])
            material = int(entry["material_index"])
            # The id is checked against the name table before the range is checked against the
            # element count: a run naming material 9 of 3 has no name and no parameters, and
            # the contradiction is with the table the file just read.
            if material < 0 or material >= self.num_materials:
                raise AtreeFormatError(
                    "material range at element %d names material %d, the material table "
                    "has %d entries" % (first, material, self.num_materials)
                )
            if count < 0 or first < 0 or first + count > total:
                raise AtreeFormatError(
                    "material range [%d, %d) does not fit %d elements"
                    % (first, first + count, total)
                )
            if first != cursor:
                raise AtreeFormatError(
                    "material ranges are not contiguous: expected offset %d, got %d"
                    % (cursor, first)
                )
            out[first : first + count] = np.uint32(material)
            cursor = first + count
        if cursor != total:
            raise AtreeFormatError(
                "material ranges cover %d of %d elements" % (cursor, total)
            )
        return out

    def material_ids_of_representation(self, representation: int) -> np.ndarray:
        index = self._check_representation(representation)
        row = self.representation_rows[index]
        return self._expand_material_ranges(
            self._material_ranges_of(index, row), self._element_count(index, row)
        )

    # -- decoding -------------------------------------------------------------

    def geometry(self, representation: int) -> FallbackGeometry:
        representation = self._check_representation(representation)
        cache = getattr(self, "_geometry_cache", None)
        if cache is None:
            cache = {}
            self._geometry_cache = cache
        if representation in cache:
            return cache[representation]
        row = self.representation_rows[representation]
        if self.is_voxel_representation(representation):
            geo = self._decode_voxels(representation, row)
        else:
            geo = self._decode_mesh(representation, row)
        cache[representation] = geo
        return geo

    def _decode_attributes(self, records: np.ndarray, decode_info: np.ndarray,
                           report_colors: bool = True) -> Dict[str, object]:
        count = int(records.shape[0])
        stride = int(records.shape[1]) if count else 0
        uv_start = stride - 4 * self.num_tex_coords
        normals = np.zeros((count, 3), dtype=np.float32)
        if count:
            # ``self.normal_bits`` and not ``self.normal_bits or 8``: ``_parse`` refuses any
            # other value the way ``core.container.Header.validate`` does, so the fallback
            # would be reading a header that never got here, and a default spelled a second
            # time is how a quantum stops being one rule (contract 10.71).
            normals = octahedron_decode_arrays(
                records[:, 0].astype(np.float32), records[:, 1].astype(np.float32), self.normal_bits
            )
        tangents = None
        if self.has_tangents and count:
            tx = records[:, 4].astype(np.float32)
            ty = records[:, 5].astype(np.float32)
            tw = np.where(records[:, 6] == 0xFF, 1.0, -1.0).astype(np.float32)
            base = octahedron_decode_arrays(tx, ty, self.normal_bits)
            tangents = np.concatenate([base, tw.reshape(-1, 1)], axis=1).astype(np.float32)
        colors = None
        color_slot = 8 if self.has_tangents else 4
        # The color lane is in every record whether or not the header says the asset had vertex
        # colors: ``getAttributeStride`` counts ``ColorBytes`` unconditionally and ``appendColor``
        # runs for every record, writing white where the source had none. That is a fact about the
        # bytes, not about the channel this mirror reports. ``core.resource._decode_mesh_representation``
        # hands the same record array to ``core.decode.decode_attributes`` with
        # ``has_colors=self.has_vertex_colors``, so a mesh of an asset that left the flag off comes
        # back with ``colors=None`` there; reporting the filler as a column here would make the two
        # readers disagree on the one question the render layer asks -- ``has_color`` gates the
        # ``vertex_color`` channel, and contract 9.3 refuses tinting a surface with nothing. A
        # voxel's colour is data either way (``resource.py`` passes ``True``), rgb being the
        # material-facing colour and alpha the ``voxel_ndf`` payload, so the caller decides which
        # rule applies by passing ``mesh_colors``.
        if count and report_colors:
            colors = records[:, color_slot : color_slot + 4].astype(np.float32) / np.float32(255.0)
        uv_sets: List[np.ndarray] = []
        bias = np.asarray(decode_info["uv_bias"], dtype=np.float32)
        scale = np.asarray(decode_info["uv_scale"], dtype=np.float32)
        for uv_index in range(self.num_tex_coords):
            if not count:
                uv_sets.append(np.zeros((0, 2), dtype=np.float32))
                continue
            lo = uv_start + 4 * uv_index
            q = records[:, lo : lo + 4].astype(np.float32)
            u = q[:, 0] + q[:, 1] * np.float32(256.0)
            v = q[:, 2] + q[:, 3] * np.float32(256.0)
            uv_sets.append(
                np.stack(
                    [bias[uv_index][0] + u * scale[uv_index][0], bias[uv_index][1] + v * scale[uv_index][1]],
                    axis=1,
                ).astype(np.float32)
            )
        return {"normals": normals, "tangents": tangents, "colors": colors, "uv_sets": uv_sets}

    def _decode_mesh(self, representation: int, row: np.void) -> FallbackGeometry:
        count = int(row["num_verts"])
        start = int(row["position_offset"])
        tri_count = int(row["num_tris"])
        index_start = int(row["index_offset"])
        attr_start = int(row["attribute_offset"])
        # The record width is the header's answer, not something this representation may claim beside
        # it, so it is checked first: reading a record at a width the flags never declared puts
        # every later field on the wrong bytes, and the range checks below would then be
        # measuring a slice that means nothing. The old code wrote ``or`` here, which turned a
        # stored zero into the header's own number and made the disagreement invisible.
        # ``core.resource._decode_mesh_representation`` checks the stride first for the same reason.
        stride = int(row["attribute_stride"])
        want = self.attribute_stride
        if stride != want:
            raise AtreeFormatError(
                "representation %d declares an attribute stride of %d, the header flags make it %d"
                % (representation, stride, want)
            )
        # Every range is checked against the array it indexes before it is sliced, which is
        # what ``core.resource`` does for the same three fields. numpy clips an over running
        # slice instead of raising, so a representation claiming more than the file holds used to
        # decode into a shorter array whose attribute rows still had the claimed count --
        # the two readers agreeing by accident rather than by rule.
        if start + count > self.mesh_positions.shape[0]:
            raise AtreeFormatError(
                "representation %d positions [%d, %d) exceed the mesh position array"
                % (representation, start, start + count)
            )
        if index_start + tri_count * 3 > self.mesh_indices.size:
            raise AtreeFormatError(
                "representation %d indices [%d, %d) exceed the mesh index array"
                % (representation, index_start, index_start + tri_count * 3)
            )
        positions = self.mesh_positions[start : start + count].astype(np.float32)
        indices = self.mesh_indices[index_start : index_start + tri_count * 3].astype(np.uint32)
        # One stream for both kinds: a mesh row's vertices sit in the same blob as every
        # representation's voxels, so the base is the row's own ``attribute_offset``.
        stream = self.attributes
        if count:
            if attr_start < 0 or attr_start + stride * count > stream.nbytes:
                raise AtreeFormatError(
                    "attribute range [%d, %d) is outside the %d byte stream"
                    % (attr_start, attr_start + stride * count, stream.nbytes)
                )
            records = stream[attr_start : attr_start + stride * count].reshape(count, stride)
        else:
            records = np.zeros((0, stride), dtype=np.uint8)
        attrs = self._decode_attributes(
            records, self.decode_infos[int(row["decode_info_index"])],
            bool(self.has_vertex_colors),
        )
        return FallbackGeometry(
            representation_index=representation,
            kind="mesh",
            space=self.representation_space(representation),
            # The stored field, which the builder writes as 0 for a mesh. Hardcoding it here
            # would make this reader disagree with the array both readers expose as
            # ``representations``, and a non zero mesh lod_error is a contradiction worth seeing.
            lod_error=float(row["lod_error"]),
            positions=positions,
            indices=indices,
            element_material=self._per_triangle_material(representation, row),
            voxel_size=0.0,
            bounds=positions_bounds(positions),
            **attrs
        )

    def _per_triangle_material(self, representation: int, row: np.void) -> np.ndarray:
        """Material id per triangle, tiling ``num_tris`` exactly.

        The old copy wrote the ranges into a zero array with no coverage check, so a representation
        whose range table stopped early answered with material 0 for the rest of its triangles
        -- a plausible looking render of a contradiction. Both readers refuse it now.
        """
        return self._expand_material_ranges(self._material_ranges_of(representation, row), int(row["num_tris"]))

    def _decode_voxels(self, representation: int, row: np.void) -> FallbackGeometry:
        brick_start = int(row["brick_offset"])
        brick_count = int(row["num_bricks"])
        # The same refusals ``core.resource._decode_voxel_representation`` makes before it trusts a
        # brick: a range running past the array and a mask total disagreeing with the representation's
        # own voxel count. Clipping the slice instead would decode a representation with fewer bricks
        # than it claims, and the attribute stream would still be read at the claimed count.
        if brick_start + brick_count > self.bricks.shape[0]:
            raise AtreeFormatError(
                "representation %d bricks [%d, %d) exceed the brick array"
                % (representation, brick_start, brick_start + brick_count)
            )
        bricks = self.bricks[brick_start : brick_start + brick_count]
        mask = (bitreverse32(bricks["voxel_mask"][:, 0]) << np.uint64(32)) | bitreverse32(
            bricks["voxel_mask"][:, 1]
        )
        counts = popcount64(mask)
        total = int(counts.sum())
        claimed = int(row["num_voxels"])
        if total != claimed:
            raise AtreeFormatError(
                "representation %d brick masks hold %d voxels, its header says %d"
                % (representation, total, claimed)
            )
        # FORMAT.md 4 orders the bricks of a representation by strictly increasing ``vertex_offset``,
        # which a mask holding nothing cannot do: it would start on the same index as its
        # predecessor. ``core.resource`` refuses the same shape for the same reason.
        empty = np.flatnonzero(counts == 0)
        if empty.size:
            at = int(empty[0])
            raise AtreeFormatError(
                "representation %d brick %d holds no voxel, which the strictly increasing "
                "vertex_offset rule forbids" % (representation, at)
            )
        # A representation with no bricks is still read through the stride and base checks below rather
        # than returned early, because the production reader runs them too and a representation that
        # states a zero brick count inside a record layout it cannot hold is a corrupt file, not
        # an empty look.
        starts = np.concatenate([[0], np.cumsum(counts)])[:-1].astype(np.int64)
        brick_order = np.repeat(np.arange(brick_count, dtype=np.int64), counts)
        # Voxel records follow ascending mask bit order inside each brick, so the
        # bit slot of record k is found by walking the bits and filling the
        # next free slot of every brick that has that bit set.
        bits = np.zeros(total, dtype=np.int64)
        taken = np.zeros(brick_count, dtype=np.int64)
        for bit in range(64):
            selected = np.nonzero(((mask >> np.uint64(bit)) & np.uint64(1)).astype(np.int8))[0].astype(np.int64)
            if selected.size == 0:
                continue
            bits[starts[selected] + taken[selected]] = bit
            taken[selected] += 1
        low = bricks["position_and_max"][:, 0].astype(np.int64)
        high = bricks["position_and_max"][:, 1].astype(np.int64)
        origin = np.stack(
            [
                sign_extend((low >> 6) & ((1 << 19) - 1), 19),
                sign_extend(((low >> 25) | (high << 7)) & ((1 << 19) - 1), 19),
                sign_extend((high >> 12) & ((1 << 19) - 1), 19),
            ],
            axis=1,
        )
        block_max = np.stack([(low & 3) + 1, ((low >> 2) & 3) + 1, ((low >> 4) & 3) + 1], axis=1)
        offsets = np.stack([bits & 3, (bits >> 2) & 3, (bits >> 4) & 3], axis=1)
        # The voxel centers are scaled last, once the edge below is known to be a length, so a
        # representation that stores zero never gets a box the reader invented (contract 10.71).
        # The record width is the header's answer, not something this representation may claim
        # beside it: reading a record at a width the flags never declared lands every field
        # on the wrong bytes and still decodes into plausible vectors (contract 10.71). The
        # old code wrote ``or`` here, which turned a stored zero into the header's own number
        # and made the disagreement invisible.
        stride = int(row["attribute_stride"])
        want = self.attribute_stride
        if stride != want:
            raise AtreeFormatError(
                "representation %d declares an attribute stride of %d, the header flags make "
                "it %d" % (representation, stride, want)
            )
        attr_off = int(row["attribute_offset"])
        if attr_off % stride:
            raise AtreeFormatError(
                "representation %d attributes start at byte %d, mid record of a %d byte stride"
                % (representation, attr_off, stride)
            )
        base = attr_off // stride
        # ``vertex_offset`` counts from this representation's first voxel, as the builder writes
        # it, so the first brick of a representation starts at 0 and the stream position of a
        # voxel is the row's own base plus that number. A file whose first brick starts elsewhere
        # has a brick table and an attribute range that do not describe each other, and anything
        # short of refusing it -- subtracting a base, adding one -- is the reader inventing the
        # numbering the container withheld.
        first = int(bricks["vertex_offset"][0]) if brick_count else 0
        if first != 0:
            raise AtreeFormatError(
                "representation %d starts its bricks at voxel %d, a vertex offset counts from "
                "the representation's own first voxel" % (representation, first)
            )
        local = bricks["vertex_offset"].astype(np.int64)
        if brick_count > 1:
            gaps = np.diff(local)
            wrong = np.flatnonzero(gaps != counts[:-1].astype(np.int64))
            if wrong.size:
                at = int(wrong[0])
                raise AtreeFormatError(
                    "representation %d brick %d starts %d voxels after brick %d, which holds %d"
                    % (representation, at + 1, int(gaps[at]), at, int(counts[at]))
                )
        inner = np.arange(total, dtype=np.int64) - starts[brick_order]
        lod = float(row["lod_error"])
        # ``lod_error`` is the voxel edge: it scales the centers below and the box the renderer
        # expands from them, and it is the only pitch the container stores, so ``voxel_size`` is
        # a copy of this number rather than a measurement (FORMAT.md 4). A zero or negative
        # value collapses the representation onto one point, which is a decode error rather than an
        # empty look. It is checked here, after the brick chain, because that is where the
        # production reader checks it, and the parity tests compare which refusal a doubly
        # corrupt representation reports.
        if not lod > 0.0:
            raise AtreeFormatError(
                "voxel representation %d has lod_error %g, which is not a positive voxel edge"
                % (representation, lod)
            )
        positions = (
            origin[brick_order].astype(np.float32) + offsets.astype(np.float32) + np.float32(0.5)
        ) * np.float32(lod)
        # Representation relative record indices, plus the base this row's ``attribute_offset``
        # puts them on, so the gather indexes the shared stream the way the file lays it out.
        record = base + bricks["vertex_offset"].astype(np.int64)[brick_order] + inner
        all_attributes = self.attributes
        limit = int(all_attributes.shape[0])
        if attr_off + total * stride > limit:
            raise AtreeFormatError(
                "representation %d voxel attribute range [%d, %d) is outside the %d byte stream"
                % (representation, attr_off, attr_off + total * stride, limit)
            )
        if record.size:
            lowest = int(record.min())
            highest = int(record.max())
            if lowest < 0 or highest >= limit:
                raise AtreeFormatError(
                    "representation %d voxel records run %d..%d, the attribute array holds %d"
                    % (representation, lowest, highest, limit)
                )
        gathered = all_attributes[(record * stride)[:, None] + np.arange(stride)[None, :]]
        # ``report_colors`` stays True here and only here: the core reader hands a voxel
        # representation's records to ``decode_attributes`` with the colour flag forced on
        # (``core/resource.py``), because the builder writes real shading into that lane for a
        # voxel whatever the header says about mesh surfaces.
        attrs = self._decode_attributes(gathered, self.decode_infos[int(row["decode_info_index"])])
        per_brick = self._per_brick_material(representation, row)
        bounds = positions_bounds(positions)
        return FallbackGeometry(
            representation_index=representation,
            kind="voxel",
            space=self.representation_space(representation),
            lod_error=lod,
            positions=positions.astype(np.float32),
            indices=np.zeros(0, dtype=np.uint32),
            # Contract section 3 keeps element_material per element: per triangle for a
            # mesh representation, per brick for a voxel one. Spreading it over vertices here
            # would be a second, different shape from what atreeviewer.core returns and
            # from what render/geometry.py validates.
            element_material=per_brick.astype(np.uint32),
            voxel_size=lod,
            voxel_ndf=1 if self.voxel_ndf else 0,
            bounds=bounds,
            # The four per brick arrays of contract section 3, under the names ``Geometry``
            # gives them. ``brick_extent`` is the stored ``block_max``, so the box a brick
            # draws is the range the file states and not a lattice re-derived from the
            # float centers; without these rows the render layer cannot answer a brick
            # granularity at all and the fallback reader silently had no such mode.
            brick_counts=counts.astype(np.int32),
            voxel_brick_index=brick_order.astype(np.int64),
            brick_origin=origin.astype(np.int32),
            brick_extent=block_max.astype(np.int32),
            **attrs,
        )

    def _per_brick_material(self, representation: int, row: np.void) -> np.ndarray:
        """Material id per brick, tiling ``num_bricks`` exactly.

        The element of a voxel representation is the brick, not the voxel, which is what
        ``core.decode.element_material_from_ranges`` is handed as ``num_bricks``; the old copy
        zero filled whatever the ranges did not reach, so a short range table looked like a
        representation that had one more material than the file named.
        """
        return self._expand_material_ranges(
            self._material_ranges_of(representation, row), int(row["num_bricks"])
        )

    # -- reporting ------------------------------------------------------------

    def summary(self) -> Dict[str, object]:
        representation_rows = self.representation_rows
        types = representation_rows["type"] if representation_rows.shape[0] else np.zeros(0, dtype="<u4")
        is_voxel = types == REPRESENTATION_TYPE_VOXEL
        voxel_reps = int(np.count_nonzero(is_voxel)) if representation_rows.shape[0] else 0
        mesh_reps = int(representation_rows.shape[0]) - voxel_reps
        voxels = int(sum(int(v) for v in representation_rows["num_voxels"][is_voxel])) if representation_rows.shape[0] else 0
        triangles = (
            int(sum(int(v) for v in representation_rows["num_tris"][~is_voxel])) if representation_rows.shape[0] else 0
        )
        instances = self.instances
        leaf_nodes = int(sum(1 for i in range(self.node_count()) if self.is_leaf(i)))
        # There is no builder version key and no source-surface id list: the header carries no
        # string field, and ``PackedInstance`` is a transform and a scale, so a per instance part
        # id is not something a container states. The oracle invents neither.
        return {
            "path": self.path.replace("\\", "/"),
            "backend": "fallback",
            "container_version": self.container_version,
            "format_version": self.format_version,
            "flags": self.flags,
            "compressed": self.compressed,
            "payload_size": self.payload_size,
            "num_materials": self.num_materials,
            "material_names": list(self.material_names),
            "num_tex_coords": self.num_tex_coords,
            "has_tangents": self.has_tangents,
            "has_vertex_colors": self.has_vertex_colors,
            "normal_bits": int(self.normal_bits),
            "uv_bits": int(self.uv_bits),
            "voxel_materials_mask": self.voxel_materials_mask,
            "num_rays": self.num_rays,
            "ray_backup": self.ray_backup,
            "separable": self.separable,
            "voxel_ndf": self.voxel_ndf,
            "voxel_opacity": self.voxel_opacity,
            "normal_precision": self.normal_precision,
            "bounds_min": [float(v) for v in self.bounds_min],
            "bounds_max": [float(v) for v in self.bounds_max],
            "lod_sphere": [float(v) for v in self.lod_sphere],
            "counts": {name: int(value) for name, value in dict(self.counts).items()},
            "nodes": self.node_count(),
            "representations": int(representation_rows.shape[0]),
            "voxel_representations": voxel_reps,
            "mesh_representations": mesh_reps,
            "voxels": voxels,
            "triangles": triangles,
            "bricks": int(self.bricks.shape[0]),
            "instances": int(instances.shape[0]),
            "leaf_nodes": leaf_nodes,
            "internal_nodes": self.node_count() - leaf_nodes,
        }


def octahedron_decode_arrays(x: np.ndarray, y: np.ndarray, bits: int) -> np.ndarray:
    """Vectorized form of the C++ octahedronDecode for 8 bit coordinates."""
    # The same guard ``core.decode.octahedron_decode_xy`` carries. ``_parse`` refuses a
    # header that claims anything but 8, so the reader cannot reach this with a bad count;
    # a direct caller can, and bits outside 1..8 divides by a quantum the two u8 lanes were
    # never written in -- 0 divides by zero and 16 reads back the pair scaled to nothing.
    if bits < 1 or bits > NORMAL_BITS_STORED:
        raise AtreeFormatError(
            "octahedral bit count out of range 1..%d: %d" % (NORMAL_BITS_STORED, bits)
        )
    qmax = np.float32((1 << int(bits)) - 1)
    fx = x.astype(np.float32) * np.float32(2.0) / qmax - np.float32(1.0)
    fy = y.astype(np.float32) * np.float32(2.0) / qmax - np.float32(1.0)
    fz = np.float32(1.0) - np.abs(fx) - np.abs(fy)
    t = np.clip(-fz, 0.0, 1.0).astype(np.float32)
    fx = fx + np.where(fx >= 0, -t, t)
    fy = fy + np.where(fy >= 0, -t, t)
    out = np.stack([fx, fy, fz], axis=1)
    length = np.sqrt(np.sum(out * out, axis=1, keepdims=True))
    length = np.where(length > 0, length, np.float32(1.0))
    return (out / length).astype(np.float32)


class OrbitCamera(object):
    """Stand in for :class:`atreeviewer.core.camera.OrbitCamera` (contract 9.1.2).

    Spelled out again, exactly the way ``ARRAY_NAMES`` above is: the point of this module is
    an implementation that can disagree, and ``CameraParityTest`` in
    ``tests/test_cli_end_to_end.py`` makes sure it does not. The numbers are dev1's, not
    estimates -- :meth:`fit` takes the one ``(2, 3)`` bounds block ``AtreeResource.bounds``
    produces (the controller and ``camera_util.fit_view`` both hand it that shape), the drag
    method is ``rotate``, ``eye`` is a property, ``up`` is an attribute, and there is no
    projection here at all, because depth range and clip convention belong to the render
    layer. A placeholder the controller cannot drive is worse than no placeholder, and until
    this restatement ``load`` itself failed on a machine that had to use it: ``fit`` wanted two
    arguments, ``rotate`` was named ``orbit``, and ``eye`` was a method.
    """

    #: Mirrors ``atreeviewer.core.camera``; pinned value for value by CameraParityTest.
    YAW_SPEED = 0.01
    PITCH_SPEED = 0.01
    PITCH_LIMIT = 1.45
    PAN_PIXELS_PER_FRUSTUM_HEIGHT = 1000.0
    PAN_REFERENCE_FOV_DEG = 50.0
    ZOOM_IN_FACTOR = 0.9
    ZOOM_OUT_FACTOR = 1.1
    MIN_DISTANCE = 1e-5
    MAX_DISTANCE = 1e7
    FIT_MARGIN = 1.7
    DEFAULT_UP = (0.0, 1.0, 0.0)
    DEFAULT_YAW = 0.75
    DEFAULT_PITCH = 0.45
    DEFAULT_DISTANCE = 10.0

    def __init__(self, up: Optional[Sequence[float]] = None) -> None:
        self.up = np.asarray(self.DEFAULT_UP if up is None else up, dtype=np.float64).reshape(3)
        reference = (
            np.array([1.0, 0.0, 0.0], dtype=np.float64)
            if abs(float(self.up[0])) < 0.9
            else np.array([0.0, 1.0, 0.0], dtype=np.float64)
        )
        self._right = self._unit(np.cross(reference, self.up), reference)
        self._fwd = self._unit(np.cross(self._right, self.up), self._right)
        self.target = np.zeros(3, dtype=np.float64)
        self.distance = float(self.DEFAULT_DISTANCE)
        self.yaw = float(self.DEFAULT_YAW)
        self.pitch = float(self.DEFAULT_PITCH)
        #: Kept for ``state()`` only: the controller counts its own camera revisions, because
        #: a framing and a drag both belong to the session rather than to this object.
        self.revision = 0

    @staticmethod
    def _unit(vector: np.ndarray, fallback: np.ndarray) -> np.ndarray:
        length = float(np.linalg.norm(vector))
        if length < 1e-9:
            return np.asarray(fallback, dtype=np.float64)
        return (vector / length).astype(np.float64)

    def set_up(self, up: Sequence[float]) -> None:
        """Switch the world up direction and rebuild the orbit basis."""
        self.up = self._unit(np.asarray(up, dtype=np.float64).reshape(3), np.array([0.0, 1.0, 0.0]))
        reference = (
            np.array([1.0, 0.0, 0.0], dtype=np.float64)
            if abs(float(self.up[0])) < 0.9
            else np.array([0.0, 1.0, 0.0], dtype=np.float64)
        )
        self._right = self._unit(np.cross(reference, self.up), reference)
        self._fwd = self._unit(np.cross(self._right, self.up), self._right)
        self.revision += 1

    def eye_dir(self) -> np.ndarray:
        """Unit vector from the target to the eye, in world coordinates."""
        cos_pitch = math.cos(self.pitch)
        sin_pitch = math.sin(self.pitch)
        return (
            (cos_pitch * math.cos(self.yaw)) * self._right
            + (cos_pitch * math.sin(self.yaw)) * self._fwd
            + sin_pitch * self.up
        )

    @property
    def eye(self) -> np.ndarray:
        return self.target + self.eye_dir() * self.distance

    def right(self) -> np.ndarray:
        return self._right.copy()

    def forward(self) -> np.ndarray:
        """Unit vector pointing from the eye to the target."""
        return -self.eye_dir()

    def fit(self, bounds: object) -> "OrbitCamera":
        """Center on a bounds block and pull back far enough to hold it."""
        bmin, bmax = _as_bounds_pair(bounds)
        self.target = ((bmin + bmax) * 0.5).astype(np.float64)
        diagonal = float(np.linalg.norm(bmax - bmin))
        self.distance = float(max(diagonal * self.FIT_MARGIN, 1e-3))
        self.revision += 1
        return self

    def rotate(self, dx: float, dy: float) -> None:
        """Screen space drag: right increases yaw, up increases pitch."""
        self.yaw += float(dx) * self.YAW_SPEED
        self.pitch = float(min(max(self.pitch + float(dy) * self.PITCH_SPEED, -self.PITCH_LIMIT), self.PITCH_LIMIT))
        self.revision += 1

    def pan(self, dx: float, dy: float) -> None:
        """Drag the scene with the cursor, scaled by the orbit distance.

        The window size is not an input, as in ``core.camera``: one pixel is a fixed
        fraction of the frustum height at the pivot, so a drag keeps its feel across
        a resize.
        """
        eye = self.eye
        forward = self._unit(self.target - eye, self._fwd * -1.0)
        right = self._unit(np.cross(forward, self.up), self._right)
        up = np.cross(right, forward)
        scale = (
            self.distance
            * 2.0
            * math.tan(math.radians(self.PAN_REFERENCE_FOV_DEG) * 0.5)
            / self.PAN_PIXELS_PER_FRUSTUM_HEIGHT
        )
        self.target = self.target - right * (float(dx) * scale) + up * (float(dy) * scale)
        self.revision += 1

    def zoom(self, delta: float) -> None:
        """Wheel zoom; a positive delta moves the eye closer, zero leaves it put."""
        step = float(delta)
        if step == 0.0:
            return
        factor = self.ZOOM_IN_FACTOR if step > 0 else self.ZOOM_OUT_FACTOR
        self.distance = float(min(max(self.distance * factor, self.MIN_DISTANCE), self.MAX_DISTANCE))
        self.revision += 1

    def view_matrix(self) -> np.ndarray:
        """(4, 4) float32 view matrix, gluLookAt layout, acts on column vectors."""
        eye = self.eye
        forward = self._unit(self.target - eye, self._fwd * -1.0)
        side = self._unit(np.cross(forward, self.up), self._right)
        up = np.cross(side, forward)
        out = np.eye(4, dtype=np.float64)
        out[0, :3] = side
        out[1, :3] = up
        out[2, :3] = -forward
        out[0, 3] = -float(side @ eye)
        out[1, 3] = -float(up @ eye)
        out[2, 3] = float(forward @ eye)
        return out.astype(np.float32)

    def state(self) -> Dict[str, object]:
        return {
            "target": [float(v) for v in self.target],
            "distance": float(self.distance),
            "yaw": float(self.yaw),
            "pitch": float(self.pitch),
            "up": [float(v) for v in self.up],
            "eye": [float(v) for v in self.eye],
            "revision": int(self.revision),
        }


def _as_bounds_pair(bounds: object) -> Tuple[np.ndarray, np.ndarray]:
    """Read a ``(2, 3)`` block, a flat six, or a ``(min, max)`` pair as two vectors."""
    if isinstance(bounds, (tuple, list)) and len(bounds) == 2:
        try:
            first = np.asarray(bounds[0], dtype=np.float32)
            second = np.asarray(bounds[1], dtype=np.float32)
        except (TypeError, ValueError):
            first = second = None
        if first is not None and second is not None and first.size == 3 and second.size == 3:
            return first.reshape(3).copy(), second.reshape(3).copy()
    arr = np.asarray(bounds, dtype=np.float32)
    if arr.shape == (2, 3):
        return arr[0].copy(), arr[1].copy()
    if arr.size == 6:
        flat = arr.reshape(6)
        return flat[:3].copy(), flat[3:].copy()
    raise ValueError("bounds must be (2, 3) or a (min, max) pair, got %r" % (arr.shape,))
