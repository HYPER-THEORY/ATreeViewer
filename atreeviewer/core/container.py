"""The .atree container: 168 byte ATRE header plus an lz4 or raw payload.

The binary layout is reproduced field for field from the builder sources in
``ARP/Source/AssemblyTree/Builder`` (``AssemblyTreeResources.h`` and
``AssemblyTreeResources.cpp``). See ``docs/FORMAT.md`` for a prose description.

This is the format 5 layout. Mesh vertices and voxels share one ``attributes``
stream, so the header carries eleven array counts, and the four bytes at
offset 164 are the alignment tail of the builder's 8-byte-aligned ``FileHeader``,
never read and never validated. The version gate in :meth:`ContainerHeader.validate`
refuses any other ``formatVersion`` before a byte is interpreted, and there is no
compatibility branch or toggle to remove later.

Everything here stays at the byte level: :func:`read_container` returns the
parsed header plus the uncompressed payload as a single ``uint8`` numpy array,
and :func:`array_views` carves zero copy ``np.frombuffer`` views of the eleven
arrays out of it. No element of a geometry stream is ever decoded in a Python loop.
The one walk :func:`array_views` does run is over the node table (:func:`validate_tree`),
which counts rows rather than vertices: a node table that is not one pre-order tree, or a
voxel span whose ``lod_error`` falls, is refused on load. It is stated here rather than
only in the layer above so this reader and :mod:`atreeviewer.cli._fallback` refuse the same
file for the same reason at the same point.
"""

from __future__ import annotations

from pathlib import Path
from typing import Dict, List, Optional, Tuple, Union

import numpy as np

from .errors import AtreeFormatError, AtreeIoError, single_line_ascii

MAGIC = b"ATRE"
HEADER_SIZE = 168
CONTAINER_VERSION = 2
#: ``FormatVersion`` in AssemblyTreeDefinitions.h:78. The gate reads that one number.
SUPPORTED_FORMAT_VERSIONS = (5,)
FLAG_COMPRESSED = 1
FLAG_KNOWN_BITS = FLAG_COMPRESSED
#: Bits the fixed attribute record can carry: ``appendNormal`` packs the octahedral
#: pair into two single bytes and ``appendUVs`` packs a UV pair into two u16
#: (AssemblyTreeEncode.cpp:114-152). A header claiming more describes values
#: the file has nowhere to store.
OCTAHEDRAL_FIELD_BITS = 8
UV_FIELD_BITS = 16
#: ``numTexCoords`` is a count of UV sets, and the attribute record reserves four bytes
#: per set: a fifth set has no slot in the stride either reader derives.
MAX_TEX_COORDS = 4
K_INVALID_INDEX = 0xFFFFFFFF
MAX_ARRAYS = 11
MAX_MATERIAL_NAME_BLOB = 1 << 24
#: ``appendNormal`` packs the octahedral pair into two ``u8`` lanes (see
#: :func:`attribute_dtype`), and CONTRACT.md section 2 records the field as always 8.
NORMAL_BITS_STORED = 8

#: Payload section names, in the builder's ``ArrayIndex`` enum order
#: (AssemblyTreeResources.cpp:40-53), which spells the representation sections
#: ``kArrayVoxelRepresentationIndices`` and ``kArrayRepresentations`` just as the
#: viewer does (docs/NAMING.md A01/A02). The payload is located by position, so a
#: name here documents a slot rather than addressing it.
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
#: The representation sections, spelled once so the tree checks and the error texts
#: cannot drift apart from the table order they index.
VOXEL_INDEX_ARRAY = ARRAY_NAMES[3]
REPRESENTATION_ARRAY = ARRAY_NAMES[4]

# Byte size of one element of each array, in payload order: ``kElementSizes`` in
# AssemblyTreeResources.cpp:58. The material name blob and the single attribute
# stream are byte arrays, so their element size is 1 and the real attribute stride
# is derived from the header flags (see attribute_stride). The instance record is
# 52 bytes, the representation record 56.
ARRAY_ELEMENT_SIZES = (1, 52, 76, 4, 56, 12, 64, 12, 4, 20, 1)

# Little endian, no implicit padding: the C++ FileHeader has no padding either,
# and the static_assert in the builder pins it to 168 bytes. The eleven counts
# end at 164; the four trailing bytes are the alignment pad of the builder's
# 8-byte-aligned struct, spelled as a field only so the dtype keeps that size.
HEADER_DTYPE = np.dtype(
    [
        ("magic", "S4"),
        ("container_version", "<u4"),
        ("format_version", "<u4"),
        ("flags", "<u4"),
        ("payload_size", "<u8"),
        ("voxel_materials_mask", "<u8"),
        ("num_rays", "<u4"),
        ("ray_backup", "<f4"),
        ("separable", "<u4"),
        ("voxel_ndf", "<u4"),
        ("voxel_opacity", "<u4"),
        ("normal_precision", "<i4"),
        ("normal_bits", "<u4"),
        ("uv_bits", "<u4"),
        ("num_tex_coords", "<u4"),
        ("has_tangents", "<u4"),
        ("has_vertex_colors", "<u4"),
        ("mesh_bounds_min", "<f4", (3,)),
        ("mesh_bounds_max", "<f4", (3,)),
        ("mesh_sphere", "<f4", (4,)),
        ("num_materials", "<u4"),
        ("counts", "<u4", (MAX_ARRAYS,)),
        ("unused_tail", "<u4"),
    ]
)
assert HEADER_DTYPE.itemsize == HEADER_SIZE, "header dtype must stay 168 bytes"


def _field_offsets():
    # type: () -> Dict[str, int]
    return {name: HEADER_DTYPE.fields[name][1] for name in HEADER_DTYPE.names}


HEADER_FIELD_OFFSETS = _field_offsets()

# Offsets that the contract documents, checked against the derived dtype so a
# silent field reorder cannot pass unnoticed.
DOCUMENTED_OFFSETS = {
    "magic": 0,
    "container_version": 4,
    "format_version": 8,
    "flags": 12,
    "payload_size": 16,
    "voxel_materials_mask": 24,
    "num_rays": 32,
    "ray_backup": 36,
    "separable": 40,
    "voxel_ndf": 44,
    # The builder's ``voxelOpacity``; CONTRACT.md section 2 documents the field under
    # that name and so does the fixture writer, so the reader spells it the same way
    # rather than shortening it to a bare "opacity" (the value is a lighting default,
    # not the material opacity).
    "voxel_opacity": 48,
    "normal_precision": 52,
    "normal_bits": 56,
    "uv_bits": 60,
    "num_tex_coords": 64,
    "has_tangents": 68,
    "has_vertex_colors": 72,
    "mesh_bounds_min": 76,
    "mesh_bounds_max": 88,
    "mesh_sphere": 100,
    "num_materials": 116,
    "counts": 120,
    # Pinned so the pad's position is documented, not interpreted: nothing reads
    # these bytes and no rule depends on their value.
    "unused_tail": 164,
}
for _name, _offset in DOCUMENTED_OFFSETS.items():
    assert HEADER_FIELD_OFFSETS[_name] == _offset, "header offset drift: " + _name
del _name, _offset

# Every dtype field is pinned above and nothing else is allowed: a field that
# survived the layout change without an offset entry would drift unnoticed.
assert set(DOCUMENTED_OFFSETS) == set(HEADER_DTYPE.names), (
    "header field set drifted from the documented offsets"
)


class ArraySpan(object):
    """Where one payload array lives and how wide its elements are."""

    __slots__ = ("index", "name", "count", "element_size", "byte_offset", "byte_size")

    def __init__(self, index, name, count, element_size, byte_offset, byte_size):
        # type: (int, str, int, int, int, int) -> None
        self.index = index
        self.name = name
        self.count = count
        self.element_size = element_size
        self.byte_offset = byte_offset
        self.byte_size = byte_size

    @property
    def byte_end(self):
        # type: () -> int
        return self.byte_offset + self.byte_size

    def to_dict(self):
        # type: () -> Dict[str, int]
        return {
            "index": self.index,
            "name": self.name,
            "count": self.count,
            "element_size": self.element_size,
            "byte_offset": self.byte_offset,
            "byte_size": self.byte_size,
        }

    def __repr__(self):
        # type: () -> str
        return "ArraySpan(%s count=%d bytes=[%d,%d))" % (
            self.name,
            self.count,
            self.byte_offset,
            self.byte_end,
        )


class ContainerHeader(object):
    """Parsed ATRE header with the derived array table."""

    __slots__ = (
        "magic",
        "container_version",
        "format_version",
        "flags",
        "payload_size",
        "voxel_materials_mask",
        "num_rays",
        "ray_backup",
        "separable",
        "voxel_ndf",
        "voxel_opacity",
        "normal_precision",
        "normal_bits",
        "uv_bits",
        "num_tex_coords",
        "has_tangents",
        "has_vertex_colors",
        "mesh_bounds_min",
        "mesh_bounds_max",
        "mesh_sphere",
        "num_materials",
        "counts",
        "spans",
        "source",
    )

    def __init__(self, raw, source):
        # type: (np.ndarray, Optional[str]) -> None
        if raw.size != HEADER_SIZE:
            raise AtreeFormatError(
                "header is %d bytes, expected %d" % (raw.size, HEADER_SIZE)
            )
        rec = np.frombuffer(raw.tobytes(), dtype=HEADER_DTYPE, count=1)[0]
        self.source = source
        self.magic = bytes(rec["magic"])
        self.container_version = int(rec["container_version"])
        self.format_version = int(rec["format_version"])
        self.flags = int(rec["flags"])
        self.payload_size = int(rec["payload_size"])
        self.voxel_materials_mask = int(rec["voxel_materials_mask"])
        self.num_rays = int(rec["num_rays"])
        self.ray_backup = float(rec["ray_backup"])
        self.separable = int(rec["separable"])
        self.voxel_ndf = int(rec["voxel_ndf"])
        self.voxel_opacity = int(rec["voxel_opacity"])
        self.normal_precision = int(rec["normal_precision"])
        self.normal_bits = int(rec["normal_bits"])
        self.uv_bits = int(rec["uv_bits"])
        self.num_tex_coords = int(rec["num_tex_coords"])
        self.has_tangents = int(rec["has_tangents"]) != 0
        self.has_vertex_colors = int(rec["has_vertex_colors"]) != 0
        self.mesh_bounds_min = np.array(rec["mesh_bounds_min"], dtype=np.float32)
        self.mesh_bounds_max = np.array(rec["mesh_bounds_max"], dtype=np.float32)
        self.mesh_sphere = np.array(rec["mesh_sphere"], dtype=np.float32)
        self.num_materials = int(rec["num_materials"])
        self.counts = np.array(rec["counts"], dtype=np.uint32)
        self.spans = self._build_spans()

    def _build_spans(self):
        # type: () -> List[ArraySpan]
        spans = []  # type: List[ArraySpan]
        cursor = 0
        for index in range(MAX_ARRAYS):
            count = int(self.counts[index])
            element_size = ARRAY_ELEMENT_SIZES[index]
            byte_size = count * element_size
            spans.append(
                ArraySpan(index, ARRAY_NAMES[index], count, element_size, cursor, byte_size)
            )
            cursor += byte_size
        return spans

    @property
    def compressed(self):
        # type: () -> bool
        return (self.flags & FLAG_COMPRESSED) != 0

    @property
    def attribute_stride(self):
        # type: () -> int
        """Bytes per vertex or voxel: normal, optional tangent, color, UVs.

        ``Resources::getAttributeStride`` (AssemblyTreeResources.h:221-224): the color
        slot is unconditional, so ``has_vertex_colors`` only says whether those four
        bytes are real data or the white the builder writes for inputs that lacked
        colors. This is the value every representation record's ``attribute_stride``
        column is expected to equal.
        """
        return 4 + (4 if self.has_tangents else 0) + 4 + 4 * self.num_tex_coords

    def validate(self):
        # type: () -> None
        """Raise AtreeFormatError when this header cannot describe a real file.

        The rules run in header byte order (flags at 12, then the quantum fields at
        56/60/64, then the material and payload fields) so that the message names the
        lowest lying field a corrupt header got wrong, and so that this list and the
        oracle's copy in ``cli/_fallback.py::_parse`` state one order rather than two.
        """
        if self.magic != MAGIC:
            raise AtreeFormatError(
                "not an Assembly Tree file: magic is %r, expected %r"
                % (self.magic, MAGIC)
            )
        if self.container_version != CONTAINER_VERSION:
            raise AtreeFormatError(
                "container version %d is not supported, expected %d"
                % (self.container_version, CONTAINER_VERSION)
            )
        if self.format_version not in SUPPORTED_FORMAT_VERSIONS:
            # Both numbers are spelled out: the one the file actually carries and
            # the one this build reads. The message stays generic about versions
            # because "not supported" is also what a truncated or corrupted header
            # earns, and a stale asset is not a reading the viewer offers.
            raise AtreeFormatError(
                "format version %d is not supported, this build reads format %s"
                % (
                    self.format_version,
                    "/".join(str(v) for v in SUPPORTED_FORMAT_VERSIONS),
                )
            )
        if self.flags & ~FLAG_KNOWN_BITS:
            raise AtreeFormatError(
                "unknown container flag bits 0x%x set, only 0x%x is defined"
                % (self.flags & ~FLAG_KNOWN_BITS, FLAG_COMPRESSED)
            )
        # Both limits come from the record layout, not from a preference: the attribute
        # record packs an octahedral pair as two single bytes and a UV pair as two u16, so
        # a header that claims more bits than the field holds describes values the
        # file cannot contain. Checked here rather than left to the first decode
        # because a stride that is merely wide enough still reads (contract 9.1), and
        # because the decoder cannot discover a wrong ``normal_bits`` by itself: it
        # divides by ``(1 << bits) - 1`` and hands back plausible unit vectors that are
        # all wrong (10.71). CONTRACT.md 2 states the field is always 8, so the exact
        # value is the rule rather than one number inside a range the reader likes.
        if self.normal_bits != NORMAL_BITS_STORED:
            raise AtreeFormatError(
                "normal_bits %d is not supported: the attribute record stores the "
                "octahedral pair as two %d bit lanes, and shipped assets write %d"
                % (self.normal_bits, OCTAHEDRAL_FIELD_BITS, NORMAL_BITS_STORED)
            )
        if self.uv_bits != UV_FIELD_BITS:
            raise AtreeFormatError(
                "only %d bit UV quantization is supported, got %d"
                % (UV_FIELD_BITS, self.uv_bits)
            )
        if self.num_tex_coords > MAX_TEX_COORDS:
            raise AtreeFormatError(
                "num_tex_coords %d out of range 0..%d"
                % (self.num_tex_coords, MAX_TEX_COORDS)
            )
        if self.num_materials > self.counts[0]:
            raise AtreeFormatError(
                "num_materials %d exceeds the %d byte material name blob"
                % (self.num_materials, int(self.counts[0]))
            )
        if self.counts[0] > MAX_MATERIAL_NAME_BLOB:
            raise AtreeFormatError("material name blob is implausibly large")
        expected = sum(
            int(c) * s for c, s in zip(self.counts, ARRAY_ELEMENT_SIZES)
        )
        if expected != self.payload_size:
            # Contract 9.1.3 pins this sentence word for word, so nothing may be inserted
            # between "the array table" and "which needs": the two header offsets that
            # disagree are evidence, but they belong to ``DOCUMENTED_OFFSETS`` above and to
            # docs/FORMAT.md 2, not to the message a caller has to match. Both numbers carry
            # the unit, which is what contract 9.5 asks a size disagreement to name.
            #
            # The second number is ``expected``, the total of the whole table, not an element
            # size. Round 3 checked it against the writer rather than against this file: the
            # fixture's ``counts_claim_past_payload`` assets print "which needs 7828 bytes" and
            # ``sum(counts[i] * synth_atree.ELEMENT_SIZES[i])`` recomputed from the header bytes
            # is 7828. A table of ``[0, 1, 0, ...]`` prints "needs 52 bytes" because one 52 byte
            # ``PackedInstance`` *is* the total, which is what it should read; the operand is not
            # the element size, and a degenerate table makes the two coincide.
            raise AtreeFormatError(
                "payload_size %d bytes does not match the array table, which needs "
                "%d bytes" % (self.payload_size, expected)
            )

    def to_dict(self):
        # type: () -> Dict[str, object]
        return {
            # Dead by two independent reasons, pinned by tests rather than trusted.
            # One: this method has no caller in the repository (the readers that
            # serialize a header go through ``ArraySpan.to_dict``,
            # ``MaterialParams.to_dict`` and ``OrbitCamera.to_dict``). Two: if a
            # caller is added, the "replace" handler still cannot fire, because
            # ``parse_header`` is the only construction site and it calls
            # ``validate``, which refuses any magic other than the four ASCII bytes
            # of ``MAGIC``. ``ContainerHeaderMagicTest`` pins both the exact
            # ``to_dict`` magic and that the ``!= MAGIC`` guard runs before
            # ``to_dict`` can be reached, so widening or deleting the check turns the
            # suite red instead of leaving this branch silently untested (contract
            # 10.23).
            "magic": self.magic.decode("ascii", "replace"),
            "container_version": self.container_version,
            "format_version": self.format_version,
            "flags": self.flags,
            "compressed": self.compressed,
            "payload_size": self.payload_size,
            "voxel_materials_mask": self.voxel_materials_mask,
            "num_rays": self.num_rays,
            "ray_backup": self.ray_backup,
            "separable": self.separable,
            "voxel_ndf": self.voxel_ndf,
            "voxel_opacity": self.voxel_opacity,
            "normal_precision": self.normal_precision,
            "normal_bits": self.normal_bits,
            "uv_bits": self.uv_bits,
            "num_tex_coords": self.num_tex_coords,
            "has_tangents": self.has_tangents,
            "has_vertex_colors": self.has_vertex_colors,
            "mesh_bounds_min": [float(v) for v in self.mesh_bounds_min],
            "mesh_bounds_max": [float(v) for v in self.mesh_bounds_max],
            "mesh_sphere": [float(v) for v in self.mesh_sphere],
            "num_materials": self.num_materials,
            "counts": [int(c) for c in self.counts],
            "attribute_stride": self.attribute_stride,
        }

    def __repr__(self):
        # type: () -> str
        return "ContainerHeader(format=%d container=%d payload=%d%s)" % (
            self.format_version,
            self.container_version,
            self.payload_size,
            " lz4" if self.compressed else "",
        )


def parse_header(raw):
    # type: (Union[bytes, bytearray, np.ndarray]) -> ContainerHeader
    """Parse and validate exactly ``HEADER_SIZE`` bytes of header."""
    buf = np.frombuffer(bytes(raw[:HEADER_SIZE]), dtype=np.uint8)
    if buf.size != HEADER_SIZE:
        raise AtreeFormatError(
            "file is too short to hold a %d byte ATRE header (%d bytes)"
            % (HEADER_SIZE, buf.size)
        )
    header = ContainerHeader(buf, None)
    header.validate()
    return header


def lz4_frame_length(tail):
    # type: (Union[bytes, bytearray, np.ndarray]) -> Optional[int]
    """Length of the LZ4F frame occupying ``tail``, or ``None`` if it does not parse.

    ``decompress_payload`` decodes with ``lz4.frame.decompress``, which reads exactly one frame:
    measured on a frame plus 256 filler bytes, and on two frames concatenated, it returns the
    first frame's content and never reports the bytes it did not read. So a compressed container
    can hold bytes no reader ever saw, and the only way to notice is to walk the frame, which is
    what this does. The walk is the format itself, not a library behaviour: magic (4), FLG (1),
    BD (1), then the optional fields FLG announces (ContentSize 8, Dictionary ID 4), then HC (1),
    then blocks of ``BlockSize`` (4, ``0`` = end mark) plus data plus an optional block checksum,
    then an optional content checksum.

    It is cross-checked, not trusted: against ``lz4.frame.decompress_chunk``'s documented
    "bytes consumed" return value it agrees on 14 of 15 streams (a skippable frame *before* a
    real one is the exception, because the chunked call reports only the skippable header), and
    against the four shipped assets and every compressed fixture it returns exactly the bytes
    after the header, so no real file carries a second frame or a tail. The oracle's copy in
    :mod:`atreeviewer.cli._fallback`, written the other way round, returns the same boundary on
    all 31 streams of the round-4 probe, so the sentence the two readers share does not rest on
    one reading of the frame format.

    ``None`` means "this walk cannot place the end mark", which is never treated as a defect: a
    stream the decoder accepted but the walk cannot parse would be this reader's own limitation,
    and refusing on it would invent a rule the format does not state. The caller therefore only
    refuses on a boundary the walk actually found.
    """
    blob = bytes(tail)
    pos = 0
    total = len(blob)
    while True:
        if total - pos < 4:
            return None
        magic = int.from_bytes(blob[pos:pos + 4], "little")
        if 0x184D2A50 <= magic <= 0x184D2A5F:          # skippable frame: size, then payload
            if total - pos < 8:
                return None
            pos += 8 + int.from_bytes(blob[pos + 4:pos + 8], "little")
            if pos > total:
                return None
            continue
        if not 0x184D2204 <= magic <= 0x184D220F:      # data frame, version bits 01 in FLG
            return None
        if total - pos < 7:
            return None
        flags = blob[pos + 4]
        if (flags >> 6) & 3 != 1:
            return None
        block_checksum = bool(flags & 0x10)
        content_checksum = bool(flags & 0x04)
        pos += 6                                        # magic, FLG, BD
        if flags & 0x08:                                # Content Size present
            pos += 8
        if flags & 0x02:                                # Dictionary ID present
            pos += 4
        pos += 1                                        # Header Checksum, after the options
        while True:
            if total - pos < 4:
                return None
            word = int.from_bytes(blob[pos:pos + 4], "little")
            pos += 4
            if word == 0:
                pos += 4 if content_checksum else 0
                break
            pos += word & 0x7FFFFFFF                    # high bit marks an uncompressed block
            if block_checksum:
                pos += 4
            if pos > total:
                return None
        if pos > total:
            return None
        # Stop at the first frame: that is the boundary the decode call honours, so whatever
        # follows is bytes the container never read, whether or not they start another frame.
        return pos


def decompress_payload(header, tail):
    # type: (ContainerHeader, bytes) -> np.ndarray
    """Turn the bytes after the header into ``payload_size`` uint8 elements."""
    tail = bytes(tail)
    if header.compressed:
        from .._deps import ensure_lz4

        frame = ensure_lz4()
        try:
            data = frame.decompress(tail)
        except Exception as exc:
            raise AtreeFormatError(
                "lz4 payload decode failed for %s: %s"
                % (header.source or "stream", single_line_ascii(exc))
            )
    else:
        data = tail
    if len(data) < header.payload_size:
        raise AtreeFormatError(
            "payload holds %d bytes, header promises %d bytes"
            % (len(data), header.payload_size)
        )
    # The builder ends its read with ``FALCOR_CHECK(cursor == payload.data() +
    # payload.size(), "Assembly Tree file '{}' has trailing payload data.")``: a payload
    # longer than the array table consumed is a file whose table and bytes disagree, not a
    # file with spare room. Slicing to ``payload_size`` and staying silent (what this
    # function did) let the viewer answer from a container the builder itself rejects, and
    # it hid the one case where an added section means the writer knew a layout the reader
    # does not. All three numbers are named because the disagreement is between them.
    if len(data) > header.payload_size:
        raise AtreeFormatError(
            "payload holds %d bytes, header promises %d bytes: %d trailing bytes past the "
            "array table"
            % (len(data), header.payload_size, len(data) - header.payload_size)
        )
    # The two checks above compare decoded bytes to the promise, so on the compressed path they
    # cannot see a stream that is longer than its frame: ``payload_size`` is the uncompressed size
    # (``AssemblyTreeResources.cpp:80``), the frame holds fewer bytes than that, and the decoder
    # stops at the end mark. The builder never produces such a file -- it writes one frame and
    # stops -- so a tail means the bytes after the frame belong to a layout this reader has no
    # way to verify: an appended or an overwritten-but-longer earlier bake, or garbage. The raw
    # path already refuses exactly those bytes, and a defect must not have two answers, so the
    # compressed path refuses them here with the same closing sentence.
    if header.compressed:
        frame_end = lz4_frame_length(tail)
        if frame_end is not None and frame_end < len(tail):
            raise AtreeFormatError(
                "compressed stream holds %d bytes, its frame ends at %d: %d trailing bytes past "
                "the array table"
                % (len(tail), frame_end, len(tail) - frame_end)
            )
    payload = np.frombuffer(data[: header.payload_size], dtype=np.uint8)
    if payload.size != header.payload_size:
        raise AtreeFormatError("payload view does not cover the promised bytes")
    return payload


def read_container(path):
    # type: (Union[str, Path]) -> Tuple[ContainerHeader, np.ndarray]
    """Read a ``.atree`` file, returning ``(header, payload_uint8)``."""
    path = Path(path)
    try:
        raw = path.read_bytes()
    except OSError as exc:
        raise AtreeIoError("cannot read %s: %s" % (path, single_line_ascii(exc)))
    header_bytes = raw[:HEADER_SIZE]
    try:
        header = parse_header(header_bytes)
    except AtreeFormatError as exc:
        raise AtreeFormatError("%s: %s" % (path.name, exc))
    header.source = str(path)
    payload = decompress_payload(header, raw[HEADER_SIZE:])
    return header, payload


def validate_tree(nodes, indices, representation_rows, instances, decode_infos, rep_byte_base=0):
    # type: (np.ndarray, np.ndarray, np.ndarray, np.ndarray, np.ndarray, int) -> None
    """Refuse a node table that is not one pre-order tree, and a bad reference.

    Six stages, in this order, and ``cli/_fallback.py::_check_hierarchy`` states the same six
    with the same texts: a file that breaks two rules has to be reported by the same rule by
    both readers or their cross check is measuring nothing.

    1. child fields against leaf-ness. ``is_leaf`` is ``child0 == K_INVALID_INDEX``, the
       same test ``core.model.HierarchyIndex.leaf_mask`` uses, so a node that clears child0
       yet names child1 is a node this reader calls a leaf and the tree calls a branch.
       Every named child must also be a row of the table: the marker is the only value
       allowed to sit outside ``[0, node count)``.
    2. pre-order continuity. The builder writes a node immediately after its parent, so an
       internal node's child0 is its own index plus one, and child1 opens the second
       subtree after the first one closed. Walking the edges in ascending index order then
       either reaches every node exactly once or names the first one it does not, which is
       how a shared or orphaned subtree is caught: the shape rule is what makes the walk
       terminate, because both edges point forward.
    3. voxel span against the index array length, the same relation
       ``core.model.HierarchyIndex._fill_voxel_space`` states for the whole table. Refused
       before the LOD step below, which cannot otherwise read the span safely.
    4. the LOD step inside one node's span. A node's voxel levels are stored fine to
       coarse (``voxelIndexCount`` in AssemblyTreeResources.h:63), so ``lod_error`` never
       falls along the span; equal neighbours are legal and
       expected (the shipped assets hold hundreds of ties and no decreasing step), and a
       fall is a span whose rows came from two different orders. The refusal names the byte
       the second value sits at, because "which of these two numbers is wrong" is the
       question a caller cannot answer from two floats alone. An entry that names a row past
       the representation table is skipped here, since there is no row to read an error from;
       stage 6 refuses that entry, so the skip cannot hide a bad reference.

    5. a representation naming a decode info row that does not exist (``core/resource.py``
       states the same rule). The oracle runs this scan before it touches a node row, so it
       speaks before any stage 6 candidate.

    6. the reference bounds and the space claim, merged into the oracle's single node walk. In
       one row the oracle asks, in order: the instance id, the mesh id, the mesh's claim, then
       for each entry of the node's voxel span the entry's bound and that entry's claim. Five
       rules can answer there, and which one a caller hears depends on the row and the slot
       inside the row, so the stage computes every candidate as a ``(node, slot)`` pair and lets
       the smallest pair speak. The span entry bounds and the shared claim are the two this
       reader used to leave to ``core.model.HierarchyIndex``, which answers them lazily while it
       builds the owner tables; a viewer that stays silent about a contradiction the file itself
       states cannot be the reader the migration is measured against, and the same is true of a
       representation the file puts in local space and assembly space at once.

       The last three checks are the places this reader is stricter than the display layer, which
       only ever reads the owner columns of the leaves it visits, so a row it ignores stayed
       unreported. ``HierarchyIndex`` keeps its own copies of these sentences because an
       in-memory tree it is handed by ``tests/v4synth`` never went through this function.

       These two rules were measured against the writer before they were kept: of the 84 assets
       ``synth_assets.self_check`` bakes, 6 fire them, and every one of the 6 is a file the
       fixture marks illegal or a shape probe ``HierarchyIndex._fill_voxel_space`` refuses with
       the identical sentence when this stage is disabled. No shipped asset fires either rule, so
       neither is a refusal the product did not already make -- the stage moves the refusal to
       open time, where both readers can state it the same way.
    """
    node_total = int(nodes.shape[0])
    if node_total == 0:
        return
    marker = int(K_INVALID_INDEX)
    child0 = nodes["child0"]
    child1 = nodes["child1"]
    offsets = nodes["voxel_index_offset"]
    counts = nodes["voxel_index_count"]
    index_total = int(indices.shape[0])
    rep_total = int(representation_rows.shape[0])
    lod_errors = representation_rows["lod_error"]

    # -- stage 1 and the continuity half of stage 2, one ascending row walk ----------
    for index in range(node_total):
        first = int(child0[index])
        second = int(child1[index])
        if first == marker:
            if second != marker:
                raise AtreeFormatError(
                    "node %d clears child0 but names child1 %d, so it is neither a leaf "
                    "nor a branch" % (index, second)
                )
            continue
        if first >= node_total:
            raise AtreeFormatError(
                "node %d references child0 %d, past the node count %d"
                % (index, first, node_total)
            )
        if first != index + 1:
            raise AtreeFormatError(
                "node %d starts its first subtree at %d, pre-order continuity puts it at %d"
                % (index, first, index + 1)
            )
        if second == marker:
            continue
        if second >= node_total:
            raise AtreeFormatError(
                "node %d references child1 %d, past the node count %d"
                % (index, second, node_total)
            )
        if second <= first:
            raise AtreeFormatError(
                "node %d puts child1 at %d, which is not after its child0 subtree at %d"
                % (index, second, first)
            )

    # -- stage 2, second half: every node reached exactly once from the root ---------
    reached = [0] * node_total
    reached[0] = 1
    for index in range(node_total):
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
        if first != marker:
            reached[first] += 1
        second = int(child1[index])
        if second != marker:
            reached[second] += 1

    # -- stage 3: spans against the array they index ---------------------------------
    for index in range(node_total):
        count = int(counts[index])
        if count <= 0:
            continue
        start = int(offsets[index])
        if start < 0 or start + count > index_total:
            raise AtreeFormatError(
                "node %d voxel range [%d, %d) is outside the voxel representation index "
                "array (%d entries)" % (index, start, start + count, index_total)
            )

    # -- stage 4: the LOD step within one span ---------------------------------------
    stride = int(REPRESENTATION_DTYPE.itemsize)
    lod_byte = int(REPRESENTATION_LOD_ERROR_OFFSET)
    for index in range(node_total):
        count = int(counts[index])
        if count <= 0 or rep_total == 0:
            continue
        start = int(offsets[index])
        if start < 0 or start + count > index_total:
            continue  # stage 3 refused it; the oracle's stage 5 names it the same way
        previous_error = None
        for entry in range(count):
            rep = int(indices[start + entry])
            if rep < 0 or rep >= rep_total:
                previous_error = None  # the step spans a row this file has no answer for
                continue
            value = float(lod_errors[rep])
            if previous_error is not None and value < previous_error:
                raise AtreeFormatError(
                    "node %d voxel span is not stored fine to coarse: lod_error %g then %g "
                    "at representation %d, payload byte %d"
                    % (
                        index,
                        previous_error,
                        value,
                        rep,
                        rep_byte_base + rep * stride + lod_byte,
                    )
                )
            previous_error = value

    # -- stage 5: the reference bounds, in the oracle's order ---------------------------
    # Stages 1 to 4 walk rows because the answer depends on the previous row. The decode info
    # rule is a table scan and the oracle runs it before it touches a node, so it speaks first.
    info_count = int(decode_infos.shape[0])
    instance_total = int(instances.shape[0])
    info_rows = np.flatnonzero(representation_rows["decode_info_index"] >= info_count)
    if info_rows.size:
        index = int(info_rows[0])
        raise AtreeFormatError(
            "representation %d references decode info %d, past the decode info count %d"
            % (index, int(representation_rows[index]["decode_info_index"]), info_count)
        )

    # -- stage 6: everything the oracle's one node walk decides -------------------------
    # After the decode info scan the oracle walks the node rows once, and inside a row it asks,
    # in this order: the instance index, the mesh index, the mesh claim, then for each entry of
    # the node's voxel span the entry bounds and then that entry's claim. Five rules can fire
    # there, and which one a caller hears depends on the row *and* the slot inside the row, so
    # each candidate is reduced to a ``(node, slot)`` pair and the smallest pair speaks. Ties go
    # to the earlier slot, which is how the walk hands them out: a file whose node 3 names a
    # span entry past the representation count and whose node 7 names a bad instance is reported
    # by node 3, and the same file with the two rows swapped is reported by node 7.
    #
    # The streams below are built in ascending node order, and the span entry stream is the
    # ragged node ranges flattened once, so the stage stays a table scan rather than a Python
    # row loop over the tree.
    leaf = nodes["child0"] == marker
    instance_all = nodes["instance_index"]
    mesh_all = nodes["mesh_representation_index"]
    slots = []  # type: List[Tuple[int, int]]
    sentences = []  # type: List[str]

    def offer(node: int, slot: int, sentence: str) -> None:
        slots.append((int(node), int(slot)))
        sentences.append(sentence)

    instance_rows = np.flatnonzero((instance_all != marker) & (instance_all >= instance_total))
    if instance_rows.size:
        first = int(instance_rows[0])
        offer(
            first,
            0,
            "node %d references instance %d, past the instance count %d"
            % (first, int(instance_all[first]), instance_total),
        )

    mesh_rows = np.flatnonzero((mesh_all != marker) & (mesh_all >= rep_total))
    if mesh_rows.size:
        first = int(mesh_rows[0])
        offer(
            first,
            1,
            "node %d references mesh representation %d, past the representation count %d"
            % (first, int(mesh_all[first]), rep_total),
        )

    # Every span entry of every node, tagged with the node it belongs to and its position in
    # that node's chain. Stage 3 already proved each range lands inside the index array, so the
    # gather below cannot read past ``indices``; only the row each entry names is still unknown.
    active = counts > 0
    span_nodes = np.flatnonzero(active)
    span_counts = counts[span_nodes]
    # The run starts are built in int64 on purpose: ``counts`` is an unsigned column, and a
    # concatenate that mixes it with a Python literal lands on float64, which then cannot index.
    run_starts = np.concatenate(
        (np.zeros(1, dtype=np.int64), np.cumsum(span_counts, dtype=np.int64)[:-1])
    )
    entry_nodes = np.repeat(span_nodes, span_counts)
    entry_slots = (
        np.arange(int(span_counts.sum()), dtype=np.int64) - np.repeat(run_starts, span_counts)
    ) if span_nodes.size else np.zeros(0, dtype=np.int64)
    entry_reps = (
        indices[np.repeat(offsets[span_nodes], span_counts).astype(np.int64) + entry_slots]
        if entry_nodes.size
        else np.zeros(0, dtype=np.int64)
    )

    # An entry naming a row this file does not have cannot be claimed, so the bounds candidates
    # are taken out of the claim stream: the walk raises on them before it reaches any claim.
    bad_entries = np.flatnonzero(entry_reps >= rep_total)
    claimed = np.ones(entry_reps.shape, dtype=bool)
    if bad_entries.size:
        first = int(bad_entries[0])
        offer(
            int(entry_nodes[first]),
            3 + 2 * int(entry_slots[first]),
            "node %d references voxel representation %d, past the representation count %d"
            % (int(entry_nodes[first]), int(entry_reps[first]), rep_total),
        )
        claimed[bad_entries] = False
    entry_nodes = entry_nodes[claimed]
    entry_slots = entry_slots[claimed]
    entry_reps = entry_reps[claimed]

    # Claims: a leaf's mesh row and a leaf's voxel levels are local space, an internal node's
    # voxel levels are assembly space. A representation reached under both labels has no space,
    # and the oracle names the representation rather than the node, so the first claim of a
    # representation fixes its label and the first later claim that disagrees is the answer.
    mesh_nodes = np.flatnonzero(leaf & (mesh_all != marker) & (mesh_all < rep_total))
    claim_nodes = np.concatenate((mesh_nodes, entry_nodes))
    claim_reps = np.concatenate((mesh_all[mesh_nodes], entry_reps))
    claim_slots = np.concatenate(
        (np.full(mesh_nodes.shape, 2, dtype=np.int64), 3 + 2 * entry_slots)
    )
    claim_labels = np.concatenate(
        (np.ones(mesh_nodes.shape, dtype=np.int8), np.where(leaf[entry_nodes], 1, 2).astype(np.int8))
    )
    if claim_reps.size:
        order = np.lexsort((claim_slots, claim_nodes))
        claim_nodes = claim_nodes[order]
        claim_reps = claim_reps[order]
        claim_slots = claim_slots[order]
        claim_labels = claim_labels[order]
        positions = np.arange(claim_reps.shape[0], dtype=np.int64)
        first_claim = np.full(rep_total, claim_reps.shape[0], dtype=np.int64)
        np.minimum.at(first_claim, claim_reps, positions)
        opened = positions == first_claim[claim_reps]
        label_of = np.zeros(rep_total, dtype=np.int8)
        label_of[claim_reps[opened]] = claim_labels[opened]
        disagree = np.flatnonzero(claim_labels != label_of[claim_reps])
        if disagree.size:
            first = int(disagree[0])
            offer(
                int(claim_nodes[first]),
                int(claim_slots[first]),
                "representation %d is claimed by both a leaf and an internal node, so its "
                "space is ambiguous" % int(claim_reps[first]),
            )

    if slots:
        raise AtreeFormatError(sentences[min(range(len(slots)), key=lambda i: slots[i])])


def array_views(payload, header):
    # type: (np.ndarray, ContainerHeader) -> Dict[str, np.ndarray]
    """Zero copy ``frombuffer`` view of every array named in the header table.

    Nothing is copied: each entry views ``payload``, so the caller must keep the
    payload alive for as long as it uses the arrays. ``AtreeResource`` does.

    The tree shape rules run here, at the end, because this is the first point in the
    open path where the node, index and representation views all exist: a file whose node
    table is not one tree, or whose LOD chain falls inside a span, is refused on load
    rather than when a caller happens to ask about the node that lies.
    """
    buffer = memoryview(payload.view(np.uint8))
    dtypes = array_dtypes(header)
    views = {}  # type: Dict[str, np.ndarray]
    rep_base = 0
    for span in header.spans:
        if span.byte_end > payload.nbytes:
            raise AtreeFormatError(
                "array %s needs %d bytes at offset %d, the payload holds %d bytes"
                % (span.name, span.byte_size, span.byte_offset, payload.nbytes)
            )
        dtype = dtypes[span.name]
        count = span.count
        if dtype.itemsize != span.element_size:
            count = span.byte_size // dtype.itemsize
        view = np.frombuffer(buffer, dtype=dtype, count=count, offset=span.byte_offset)
        if span.name == "mesh_positions":
            view = view.reshape((span.count, 3))
        if span.name == REPRESENTATION_ARRAY:
            rep_base = span.byte_offset
        views[span.name] = view
    validate_tree(
        views["nodes"],
        views[VOXEL_INDEX_ARRAY],
        views[REPRESENTATION_ARRAY],
        views["instances"],
        views["decode_infos"],
        rep_base,
    )
    return views


def array_dtypes(header=None):
    # type: (Optional[ContainerHeader]) -> Dict[str, np.dtype]
    """Element dtype of every payload array, keyed by array name.

    ``header`` is accepted for symmetry with the attribute dtypes; the eleven
    array layouts are version pinned and never depend on the flags. The
    ``mesh_positions`` dtype is a bare float32 because the view is reshaped to
    ``(count, 3)`` afterwards, while the header element size stays 12.
    """
    return {
        "material_names": np.dtype("u1"),
        "instances": INSTANCE_DTYPE,
        "nodes": NODE_DTYPE,
        VOXEL_INDEX_ARRAY: np.dtype("<u4"),
        REPRESENTATION_ARRAY: REPRESENTATION_DTYPE,
        "material_ranges": MATERIAL_RANGE_DTYPE,
        "decode_infos": DECODE_INFO_DTYPE,
        "mesh_positions": np.dtype("<f4"),
        "mesh_indices": np.dtype("<u4"),
        "bricks": BRICK_DTYPE,
        "attributes": np.dtype("u1"),
    }


def attribute_dtype(stride, has_tangents, has_colors, num_tex_coords, uv_bits=16):
    # type: (int, bool, bool, int, int) -> np.dtype
    """Strided record dtype for one mesh vertex or one voxel of the attribute stream.

    ``stride`` is taken from the representation record, so a file may give each
    representation its own width.
    Field layout follows ``appendNormal`` / ``appendTangent`` / ``appendColor`` /
    ``appendUVs`` in the builder (AssemblyTreeEncode.cpp:114-152): 4 byte octahedral
    normal, optional 4 byte tangent, 4 byte RGBA8 color, then
    ``num_tex_coords`` pairs of quantized u16. The color slot is unconditional:
    ``has_colors`` only records whether those bytes carry real data or the white
    written for inputs without colors, so the field is named in every dtype.
    """
    if uv_bits != 16:
        raise AtreeFormatError("only 16 bit UV quantization is supported, got %d" % uv_bits)
    if not 0 <= num_tex_coords <= 4:
        raise AtreeFormatError("num_tex_coords %d out of range 0..4" % num_tex_coords)
    names = ["normal"]
    formats = [(np.dtype("u1"), (2,))]
    offsets = [0]
    cursor = 4
    if has_tangents:
        names.append("tangent")
        # Bytes 0 and 1 are the octahedral tangentX pair, byte 2 the tangent.w
        # sign flag; byte 3 is builder padding and is not part of the field.
        formats.append((np.dtype("u1"), (3,)))
        offsets.append(cursor)
        cursor += 4
    names.append("color")
    formats.append((np.dtype("u1"), (4,)))
    offsets.append(cursor)
    cursor += 4
    for uv_index in range(num_tex_coords):
        names.append("uv%d" % uv_index)
        formats.append((np.dtype("<u2"), (2,)))
        offsets.append(cursor)
        cursor += 4
    if stride < cursor:
        raise AtreeFormatError(
            "attribute stride %d is smaller than the %d bytes the fields need"
            % (stride, cursor)
        )
    return np.dtype(
        {
            "names": names,
            "formats": formats,
            "offsets": offsets,
            "itemsize": int(stride),
        }
    )


def _material_name(raw, index):
    # type: (bytes, int) -> str
    """One blob entry, refused rather than laundered.

    ``decode(..., "replace")`` turns a corrupt byte into U+FFFD, so the viewer ends
    up showing a name the file never held and a control character slips into the
    one line CLI envelope. The bytes are therefore decoded strictly and checked for
    control characters. A printable non ASCII letter stays legal: it is asset data
    the UI displays, and the JSON layer escapes it.
    """
    try:
        text = raw.decode("utf-8")
    except UnicodeDecodeError as exc:
        raise AtreeFormatError(
            "material %d name is not valid UTF-8: %s"
            % (index, single_line_ascii(exc))
        ) from None
    control = [ch for ch in text if ord(ch) < 0x20 or ord(ch) == 0x7F]
    if control:
        raise AtreeFormatError(
            "material %d name contains control characters: %s"
            % (index, single_line_ascii(repr(text)))
        )
    return text


def split_material_names(blob, num_materials):
    # type: (np.ndarray, int) -> List[str]
    """NUL terminated names from the material blob, padded to a multiple of 4."""
    data = bytes(np.asarray(blob, dtype=np.uint8).tobytes())
    names = []  # type: List[str]
    position = 0
    for index in range(num_materials):
        end = data.find(b"\x00", position)
        if end < 0:
            raise AtreeFormatError(
                "material table is truncated: name %d has no NUL terminator" % index
            )
        names.append(_material_name(data[position:end], index))
        position = end + 1
    return names


#: ``PackedInstance`` (AssemblyTreeResources.h:32): the three transform rows and
#: the largest axis scale. A mesh representation is reached through the node,
#: not through the instance.
INSTANCE_DTYPE = np.dtype(
    [
        ("transform", "<f4", (3, 4)),
        ("max_scale", "<f4"),
    ]
)

NODE_DTYPE = np.dtype(
    [
        ("bounds_min", "<f4", (3,)),
        ("bounds_max", "<f4", (3,)),
        ("lod_sphere", "<f4", (4,)),
        ("lod_error", "<f4"),
        ("parent_lod_error", "<f4"),
        ("mip_level", "<u4"),
        ("child0", "<u4"),
        ("child1", "<u4"),
        ("instance_index", "<u4"),
        # ``meshRepresentationIndex`` of ``PackedNode`` (``AssemblyTreeResources.h:61``), whose own
        # condition is "Leaf only, else InvalidIndex": the representation row that holds this
        # leaf's mesh, and ``K_INVALID_INDEX`` on every node that is not a leaf. The reader enforces the
        # range, not the leaf test: :func:`validate_tree` refuses an index past the table on any
        # node and takes its mesh claim from ``leaf & (mesh_all != marker)``, so a non-leaf row
        # that still points inside the table is read as written rather than refused.
        ("mesh_representation_index", "<u4"),
        ("voxel_index_offset", "<u4"),
        ("voxel_index_count", "<u4"),
    ]
)

#: The 56 byte representation row (``PackedRepresentation`` in the builder source,
#: AssemblyTreeResources.h:82-104, the section named ``representations`` here): one mesh
#: or one voxel level, with the ranges it owns in the position, index, material range,
#: brick and shared attribute arrays. ``type`` is 0 for a mesh row and 1 for a voxel
#: row, a plain enum rather than a bit set; a mesh row's ``lod_error`` is zero and a
#: voxel row's is its voxel edge length. ``attribute_offset`` is a byte offset into the
#: single attribute stream and ``attribute_stride`` the record width within it.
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
    [
        ("first_element", "<u4"),
        ("num_elements", "<u4"),
        ("material_index", "<u4"),
    ]
)

DECODE_INFO_DTYPE = np.dtype(
    [
        ("uv_scale", "<f4", (4, 2)),
        ("uv_bias", "<f4", (4, 2)),
    ]
)

BRICK_DTYPE = np.dtype(
    [
        ("voxel_mask", "<u4", (2,)),
        ("position_and_max", "<u4", (2,)),
        # ``vertexOffset`` of ``PackedBrick`` (AssemblyTreeResources.h:126-141): the index,
        # relative to the representation's FIRST voxel in the shared attribute stream, of this
        # brick's first voxel; the voxels follow in mask order. It is not a stream-global
        # index: a brick row alone locates nothing, and only ``attribute_offset +
        # vertex_offset * attribute_stride`` inside the owning representation row does.
        # Highest-risk column in this table, because the 4-byte layout invites a reader to
        # keep an older global reading of it.
        ("vertex_offset", "<u4"),
    ]
)

#: ``PackedRepresentation::type`` (AssemblyTreeResources.h:84): a representation row is
#: exactly one of these two values, not a bit field.
REPRESENTATION_TYPE_MESH = 0
REPRESENTATION_TYPE_VOXEL = 1
#: Byte of ``lod_error`` inside a representation record. The voxel span step refusal
#: points at the value it complains about, so the offset is derived here rather than
#: written as a literal in two readers.
REPRESENTATION_LOD_ERROR_OFFSET = REPRESENTATION_DTYPE.fields["lod_error"][1]

for _name, _dtype in array_dtypes().items():
    assert _name in ARRAY_NAMES, "unknown array in the dtype table: " + _name
assert set(array_dtypes()) == set(ARRAY_NAMES)
del _name, _dtype

assert ARRAY_ELEMENT_SIZES[1] == INSTANCE_DTYPE.itemsize == 52
assert ARRAY_ELEMENT_SIZES[2] == NODE_DTYPE.itemsize == 76
assert ARRAY_ELEMENT_SIZES[4] == REPRESENTATION_DTYPE.itemsize == 56
assert REPRESENTATION_DTYPE.names[0] == "type"
assert ARRAY_ELEMENT_SIZES[5] == MATERIAL_RANGE_DTYPE.itemsize == 12
assert ARRAY_ELEMENT_SIZES[6] == DECODE_INFO_DTYPE.itemsize == 64
assert ARRAY_ELEMENT_SIZES[7] == 12
assert ARRAY_ELEMENT_SIZES[9] == BRICK_DTYPE.itemsize == 20
assert tuple(INSTANCE_DTYPE.names) == ("transform", "max_scale")
# The eleven counts end at 164; the builder's 8-byte-aligned struct pads the last
# four bytes, and nothing in the reader consumes them.
assert HEADER_FIELD_OFFSETS["counts"] + 4 * MAX_ARRAYS == HEADER_FIELD_OFFSETS["unused_tail"]
assert HEADER_FIELD_OFFSETS["unused_tail"] + 4 == HEADER_SIZE

__all__ = [
    "ARRAY_ELEMENT_SIZES",
    "ARRAY_NAMES",
    "BRICK_DTYPE",
    "CONTAINER_VERSION",
    "DECODE_INFO_DTYPE",
    "DOCUMENTED_OFFSETS",
    "FLAG_COMPRESSED",
    "FLAG_KNOWN_BITS",
    "HEADER_DTYPE",
    "HEADER_FIELD_OFFSETS",
    "HEADER_SIZE",
    "INSTANCE_DTYPE",
    "K_INVALID_INDEX",
    "MAGIC",
    "MATERIAL_RANGE_DTYPE",
    "MAX_TEX_COORDS",
    "NODE_DTYPE",
    "NORMAL_BITS_STORED",
    "OCTAHEDRAL_FIELD_BITS",
    "REPRESENTATION_ARRAY",
    "REPRESENTATION_DTYPE",
    "REPRESENTATION_LOD_ERROR_OFFSET",
    "REPRESENTATION_TYPE_MESH",
    "REPRESENTATION_TYPE_VOXEL",
    "SUPPORTED_FORMAT_VERSIONS",
    "UV_FIELD_BITS",
    "VOXEL_INDEX_ARRAY",
    "ArraySpan",
    "ContainerHeader",
    "array_dtypes",
    "array_views",
    "attribute_dtype",
    "decompress_payload",
    "lz4_frame_length",
    "parse_header",
    "read_container",
    "split_material_names",
    "validate_tree",
]
