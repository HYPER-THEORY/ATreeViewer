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
walks, representation lists, cluster space rules, instance transforms and
geometry decode (bricks, octahedral normals, tangents, RGBA8 colors, quantized
UVs). Only the standard library and numpy are used; no Qt, no wgpu.
"""

from __future__ import annotations

import math
import os
import struct
from typing import Dict, List, Optional, Sequence, Tuple

import numpy as np

MAGIC = b"ATRE"
HEADER_SIZE = 240
FLAG_COMPRESSED = 1
INVALID_INDEX = 0xFFFFFFFF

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
ARRAY_NAMES = (
    "material_names",
    "instances",
    "nodes",
    "voxel_cluster_indices",
    "clusters",
    "material_ranges",
    "decode_infos",
    "mesh_positions",
    "mesh_indices",
    "mesh_attributes",
    "bricks",
    "voxel_attributes",
)
ELEMENT_SIZES = (1, 56, 76, 4, 64, 12, 64, 12, 4, 1, 20, 1)

INSTANCE_DTYPE = np.dtype(
    [("part_index", "<u4"), ("transform", "<f4", (3, 4)), ("max_scale", "<f4")]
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
        ("mesh_cluster_index", "<u4"),
        ("voxel_index_offset", "<u4"),
        ("voxel_index_count", "<u4"),
    ]
)
CLUSTER_DTYPE = np.dtype(
    [
        ("flags", "<u4"),
        ("lod_error", "<f4"),
        ("decode_info_index", "<u4"),
        ("first_material_range", "<u4"),
        ("num_material_ranges", "<u4"),
        ("num_verts", "<u4"),
        ("position_offset", "<u4"),
        ("num_tris", "<u4"),
        ("index_offset", "<u4"),
        ("attribute_offset", "<u4"),
        ("attribute_stride", "<u4"),
        ("num_voxels", "<u4"),
        ("brick_offset", "<u4"),
        ("num_bricks", "<u4"),
        ("voxel_attribute_offset", "<u4"),
        ("voxel_attribute_stride", "<u4"),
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


class FallbackError(Exception):
    """Base for this module's errors, mirroring ``atreeviewer.core.errors.AtreeError``.

    Production normalizes every message through ``single_line_ascii`` in
    ``AtreeError.__init__`` (core/errors.py:34-38), so an error string can never break
    the one line ASCII CLI envelope. That guarantee was missing here: a path with a
    non ASCII directory name reached ``err: AtreeIoError: no such file: ...`` intact.
    The subclass names stay ``AtreeFormatError`` and ``AtreeIoError`` because the CLI
    prints ``type(exc).__name__`` (controller.py:421), and the equivalence tests compare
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
    through :func:`_single_line_ascii`, which drops every byte outside printable ASCII,
    so ``builder_version`` can never put a newline or a U+FFFD into the one line CLI
    envelope. The field is normalized rather than refused: an unusable value reads back
    as the empty string, which is what the summary says for an unset field either way.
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


class FallbackGeometry(object):
    """Mirror of the contract section 3 Geometry dataclass."""

    #: Every field ``core.model.Geometry`` carries. A name outside this list is a typo in a
    #: caller, and a caller that spells a field wrongly used to have it dropped without a
    #: word: ``_decode_voxels`` passed ``block_max`` for a cycle while nothing read it, so the
    #: brick box the file stores was invisible to the render layer and brick granularity had
    #: no answer at all.
    FIELDS = (
        "cluster",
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
        self.cluster = int(kwargs.get("cluster", 0))
        self.kind = str(kwargs.get("kind", "mesh"))
        self.space = str(kwargs.get("space", "part"))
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
        # ``lod_error`` for a voxel cluster and 0 for a mesh, the same identity the core
        # reader writes and FORMAT.md 4 now states: the container stores no independent pitch.
        self.brick_counts = kwargs.get("brick_counts", np.zeros(0, dtype=np.int32))
        self.voxel_brick_index = kwargs.get("voxel_brick_index", np.zeros(0, dtype=np.int64))
        self.brick_origin = kwargs.get("brick_origin", np.zeros((0, 3), dtype=np.int32))
        self.brick_extent = kwargs.get("brick_extent", np.zeros((0, 3), dtype=np.int32))

    def vertex_count(self) -> int:
        return int(self.positions.shape[0])

    def as_dict(self) -> Dict[str, object]:
        return {
            "cluster": self.cluster,
            "kind": self.kind,
            "space": self.space,
            "lod_error": self.lod_error,
            "verts": self.vertex_count(),
            "tris": int(self.indices.size // 3),
            "voxel_size": self.voxel_size,
            "has_tangents": self.tangents is not None,
            "has_colors": self.colors is not None,
            "uv_sets": len(self.uv_sets),
            # A voxel cluster's brick rows are part of what it is, and the CLI's ``geom``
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
        if len(blob) < HEADER_SIZE:
            raise AtreeFormatError("file is shorter than the 240 byte header")
        header = blob[:HEADER_SIZE]
        if header[0:4] != MAGIC:
            raise AtreeFormatError("not an Assembly Tree file (magic mismatch)")
        container_version, format_version, flags = struct.unpack_from("<III", header, 4)
        if container_version != 2:
            raise AtreeFormatError("unsupported container version %d, only 2 is readable" % container_version)
        if format_version != 3:
            raise AtreeFormatError("unsupported format version %d, only 3 is readable" % format_version)
        self.container_version = int(container_version)
        self.format_version = int(format_version)
        self.flags = int(flags)
        # ``core.container`` refuses a container whose undefined bits are set, and this
        # reader used to treat any bit pattern with bit 0 clear as "uncompressed". A flag
        # this file has no meaning for is a format this file has not read, so guessing that
        # the rest of the bytes are the layout it knows would put an unread container's
        # numbers on the screen instead of naming the bits.
        if self.flags & ~FLAG_COMPRESSED:
            raise AtreeFormatError(
                "unknown container flag bits 0x%x set, only 0x%x is defined"
                % (self.flags & ~FLAG_COMPRESSED, FLAG_COMPRESSED)
            )
        payload_size, voxel_mask = struct.unpack_from("<QQ", header, 16)
        self.payload_size = int(payload_size)
        self.voxel_materials_mask = int(voxel_mask)
        self.builder_version = _decode_cstring(header[32:96])
        self.num_rays = struct.unpack_from("<I", header, 96)[0]
        # The builder's distribution switch. The core reader has always parsed it and
        # the voxel normal rules are the first thing to ask what it says: a cluster
        # whose asset left it clear stores coverage in the colour A lane, not the
        # anisotropy, and a reader that assumed the distribution would veto a plane
        # the geometry earned on the strength of a byte that means something else.
        self.voxel_ndf = int(struct.unpack_from("<I", header, 108)[0]) != 0
        self.normal_bits = int(struct.unpack_from("<I", header, 124)[0])
        self.uv_bits = int(struct.unpack_from("<I", header, 128)[0])
        self.num_tex_coords = int(struct.unpack_from("<I", header, 132)[0])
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
        self.has_tangents = struct.unpack_from("<I", header, 136)[0] != 0
        self.has_vertex_colors = struct.unpack_from("<I", header, 140)[0] != 0
        self.bounds_min = np.array(struct.unpack_from("<3f", header, 144), dtype=np.float32)
        self.bounds_max = np.array(struct.unpack_from("<3f", header, 156), dtype=np.float32)
        self.lod_sphere = np.array(struct.unpack_from("<4f", header, 168), dtype=np.float32)
        self.num_materials = int(struct.unpack_from("<I", header, 184)[0])
        counts = [int(c) for c in struct.unpack_from("<12I", header, 188)]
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
            raise AtreeFormatError("array table needs %d bytes, header says %d" % (expected, self.payload_size))
        raw = blob[HEADER_SIZE:]
        if flags & FLAG_COMPRESSED:
            lz4 = _load_lz4()
            raw = lz4.decompress(raw)
        if len(raw) < self.payload_size:
            raise AtreeFormatError("payload is %d bytes, header promises %d" % (len(raw), self.payload_size))
        self._payload = raw[: self.payload_size]
        views: Dict[str, Tuple[int, int]] = {}
        cursor = 0
        for name, count, size in zip(ARRAY_NAMES, counts, ELEMENT_SIZES):
            views[name] = (cursor, count)
            cursor += count * size
        self._views = views
        self.material_names = self._read_material_names(raw, views["material_names"][0], counts[0], self.num_materials)

    def _slice(self, name: str) -> np.ndarray:
        offset, count = self._views[name]
        return self._payload[offset : offset + count * ELEMENT_SIZES[ARRAY_NAMES.index(name)]]

    @staticmethod
    def _read_material_names(payload: bytes, offset: int, size: int, count: int) -> List[str]:
        blob = payload[offset : offset + size]
        names: List[str] = []
        position = 0
        for index in range(count):
            end = blob.find(b"\x00", position)
            if end < 0:
                raise AtreeFormatError("material table is truncated")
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
    def clusters(self) -> np.ndarray:
        return self._array("clusters", CLUSTER_DTYPE)

    @property
    def material_ranges(self) -> np.ndarray:
        return self._array("material_ranges", MATERIAL_RANGE_DTYPE)

    @property
    def decode_infos(self) -> np.ndarray:
        return self._array("decode_infos", DECODE_INFO_DTYPE)

    @property
    def voxel_cluster_indices(self) -> np.ndarray:
        return self._array("voxel_cluster_indices", np.dtype("<u4"))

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
    def mesh_attributes(self) -> np.ndarray:
        return self._array("mesh_attributes", np.dtype("u1"))

    @property
    def voxel_attributes(self) -> np.ndarray:
        return self._array("voxel_attributes", np.dtype("u1"))

    # -- hierarchy ------------------------------------------------------------

    def node_count(self) -> int:
        return int(self.nodes.shape[0])

    def cluster_count(self) -> int:
        return int(self.clusters.shape[0])

    def is_leaf(self, node: int) -> bool:
        row = self.nodes[int(node)]
        return int(row["child0"]) == INVALID_INDEX and int(row["child1"]) == INVALID_INDEX

    def node_children(self, node: int) -> List[int]:
        row = self.nodes[int(node)]
        out = []
        for field in ("child0", "child1"):
            value = int(row[field])
            if value != INVALID_INDEX:
                out.append(value)
        return out

    def node_instance(self, node: int) -> Optional[int]:
        value = int(self.nodes[int(node)]["instance_index"])
        return None if value == INVALID_INDEX else value

    def node_voxel_clusters(self, node: int) -> List[int]:
        row = self.nodes[int(node)]
        start = int(row["voxel_index_offset"])
        count = int(row["voxel_index_count"])
        table = self.voxel_cluster_indices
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

    def part_of_mesh_cluster(self, cluster: int) -> Optional[int]:
        cluster = int(cluster)
        for row in self.nodes:
            if int(row["mesh_cluster_index"]) == cluster and int(row["instance_index"]) != INVALID_INDEX:
                return int(self.instances[int(row["instance_index"])]["part_index"])
        return None

    def instance_of_cluster(self, cluster: int) -> Optional[int]:
        cluster = int(cluster)
        for index, row in enumerate(self.nodes):
            if int(row["mesh_cluster_index"]) == cluster and int(row["instance_index"]) != INVALID_INDEX:
                return int(row["instance_index"])
            if cluster in self.node_voxel_clusters(index):
                instance = int(row["instance_index"])
                return None if instance == INVALID_INDEX else instance
        return None

    def _cluster_owner(self) -> Dict[int, str]:
        if getattr(self, "_cluster_owner_cache", None) is not None:
            return self._cluster_owner_cache  # type: ignore[return-value]
        owner: Dict[int, str] = {}
        for index in range(self.node_count()):
            space = "part" if self.is_leaf(index) else "assembly"
            mesh = int(self.nodes[index]["mesh_cluster_index"])
            if mesh != INVALID_INDEX:
                owner[mesh] = "part"
            for cluster in self.node_voxel_clusters(index):
                owner[cluster] = space
        self._cluster_owner_cache = owner
        return owner

    def cluster_space(self, cluster: int) -> str:
        return self._cluster_owner().get(int(cluster), "part")

    def is_voxel_cluster(self, cluster: int) -> bool:
        return (int(self.clusters[int(cluster)]["flags"]) & 1) != 0

    def representations(self, node: int) -> List[Dict[str, object]]:
        node = int(node)
        out: List[Dict[str, object]] = []
        clusters = self.node_voxel_clusters(node)
        table = self.clusters
        for order, cluster in enumerate(clusters):
            lod = float(table[cluster]["lod_error"])
            out.append(
                {
                    "node": node,
                    "cluster": int(cluster),
                    "kind": "voxel",
                    "lod_error": lod,
                    "label": "node %d voxel LOD %d (%.4f)" % (node, order, lod),
                }
            )
        mesh = int(self.nodes[node]["mesh_cluster_index"])
        if mesh != INVALID_INDEX:
            out.append(
                {
                    "node": node,
                    "cluster": mesh,
                    "kind": "mesh",
                    "lod_error": 0.0,
                    "label": "node %d mesh cluster %d" % (node, mesh),
                }
            )
        return out

    def material_ids_of_cluster(self, cluster: int) -> np.ndarray:
        row = self.clusters[int(cluster)]
        start = int(row["first_material_range"])
        count = int(row["num_material_ranges"])
        ranges = self.material_ranges
        per_element = int(row["num_tris"]) if not self.is_voxel_cluster(cluster) else int(row["num_bricks"])
        out = np.zeros(max(per_element, 0), dtype=np.uint32)
        for entry in ranges[start : start + count]:
            first = int(entry["first_element"])
            size = int(entry["num_elements"])
            out[first : first + size] = np.uint32(entry["material_index"])
        return out

    # -- decoding -------------------------------------------------------------

    def geometry(self, cluster: int) -> FallbackGeometry:
        cluster = int(cluster)
        cache = getattr(self, "_geometry_cache", None)
        if cache is None:
            cache = {}
            self._geometry_cache = cache
        if cluster in cache:
            return cache[cluster]
        row = self.clusters[cluster]
        if self.is_voxel_cluster(cluster):
            geo = self._decode_voxels(cluster, row)
        else:
            geo = self._decode_mesh(cluster, row)
        cache[cluster] = geo
        return geo

    def _decode_attributes(self, records: np.ndarray, decode_info: np.ndarray) -> Dict[str, object]:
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
        if count and (self.has_vertex_colors or uv_start > color_slot):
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

    def _decode_mesh(self, cluster: int, row: np.void) -> FallbackGeometry:
        count = int(row["num_verts"])
        start = int(row["position_offset"])
        # Every range is checked against the array it indexes before it is sliced, which is
        # what ``core.resource`` does for the same three fields. numpy clips an over running
        # slice instead of raising, so a cluster claiming more than the file holds used to
        # decode into a shorter array whose attribute rows still had the claimed count --
        # the two readers agreeing by accident rather than by rule.
        if start + count > self.mesh_positions.shape[0]:
            raise AtreeFormatError(
                "cluster %d positions [%d, %d) exceed the mesh position array"
                % (cluster, start, start + count)
            )
        positions = self.mesh_positions[start : start + count].astype(np.float32)
        tri_count = int(row["num_tris"])
        index_start = int(row["index_offset"])
        if index_start + tri_count * 3 > self.mesh_indices.size:
            raise AtreeFormatError(
                "cluster %d indices [%d, %d) exceed the mesh index array"
                % (cluster, index_start, index_start + tri_count * 3)
            )
        indices = self.mesh_indices[index_start : index_start + tri_count * 3].astype(np.uint32)
        # ``or`` would let a cluster that stores a zero stride read at the width the header
        # flags imply. That is the repair the core reader refuses: a record this file cannot
        # hold, read at a width the file never declared (contract 10.71).
        stride = int(row["attribute_stride"])
        want = 4 + (4 if self.has_tangents else 0) + (4 if self.has_vertex_colors else 0) + 4 * self.num_tex_coords
        if stride != want:
            raise AtreeFormatError(
                "cluster %d declares a mesh attribute stride of %d, the header flags make it %d"
                % (cluster, stride, want)
            )
        attr_start = int(row["attribute_offset"])
        if count:
            if attr_start < 0 or attr_start + stride * count > self.mesh_attributes.nbytes:
                raise AtreeFormatError(
                    "attribute range [%d, %d) is outside the %d byte stream"
                    % (attr_start, attr_start + stride * count, self.mesh_attributes.nbytes)
                )
            records = self.mesh_attributes[attr_start : attr_start + stride * count].reshape(count, stride)
        else:
            records = np.zeros((0, stride), dtype=np.uint8)
        attrs = self._decode_attributes(records, self.decode_infos[int(row["decode_info_index"])])
        if count:
            bounds = np.stack([positions.min(axis=0), positions.max(axis=0)]).astype(np.float32)
        else:
            bounds = np.zeros((2, 3), dtype=np.float32)
        return FallbackGeometry(
            cluster=cluster,
            kind="mesh",
            space=self.cluster_space(cluster),
            lod_error=0.0,
            positions=positions,
            indices=indices,
            element_material=self._per_triangle_material(tri_count, row),
            voxel_size=0.0,
            bounds=bounds,
            **attrs,
        )

    def _per_triangle_material(self, tri_count: int, row: np.void) -> np.ndarray:
        out = np.zeros(tri_count, dtype=np.uint32)
        ranges = self.material_ranges[int(row["first_material_range"]) : int(row["first_material_range"]) + int(row["num_material_ranges"])]
        for entry in ranges:
            first = int(entry["first_element"])
            out[first : first + int(entry["num_elements"])] = np.uint32(entry["material_index"])
        return out

    def _decode_voxels(self, cluster: int, row: np.void) -> FallbackGeometry:
        brick_start = int(row["brick_offset"])
        brick_count = int(row["num_bricks"])
        # The same three refusals ``core.resource._decode_voxel_cluster`` makes before it
        # touches a brick: a range running past the array, a mask total disagreeing with the
        # cluster's own voxel count, and an edge length that is not a length. Clipping the
        # slice instead would decode a cluster with fewer bricks than it claims, and the
        # attribute stream would still be read at the claimed count.
        if brick_start + brick_count > self.bricks.shape[0]:
            raise AtreeFormatError(
                "cluster %d bricks [%d, %d) exceed the brick array"
                % (cluster, brick_start, brick_start + brick_count)
            )
        bricks = self.bricks[brick_start : brick_start + brick_count]
        lod = float(row["lod_error"])
        # ``lod_error`` is the voxel edge: it scales the centers below and the box the
        # renderer expands from them, so a cluster that does not carry a positive one has no
        # volume. The core reader refuses it; reading it as zero boxes would be the second
        # implementation quietly agreeing instead of disagreeing.
        if not lod > 0.0:
            raise AtreeFormatError(
                "voxel cluster %d has lod_error %g, which is not a positive voxel edge"
                % (cluster, lod)
            )
        if bricks.shape[0] == 0:
            return FallbackGeometry(
                cluster=cluster,
                kind="voxel",
                space=self.cluster_space(cluster),
                lod_error=lod,
                voxel_size=lod,
                voxel_ndf=1 if self.voxel_ndf else 0,
                bounds=np.zeros((2, 3), dtype=np.float32),
            )
        mask = (bitreverse32(bricks["voxel_mask"][:, 0]) << np.uint64(32)) | bitreverse32(
            bricks["voxel_mask"][:, 1]
        )
        counts = popcount64(mask)
        total = int(counts.sum())
        claimed = int(row["num_voxels"])
        if total != claimed:
            raise AtreeFormatError(
                "cluster %d brick masks hold %d voxels, its header says %d"
                % (cluster, total, claimed)
            )
        # FORMAT.md 4 orders the bricks of a cluster by strictly increasing ``vertex_offset``,
        # which a mask holding nothing cannot do: it would start on the same index as its
        # predecessor. ``core.resource`` refuses the same shape for the same reason.
        empty = np.flatnonzero(counts == 0)
        if empty.size:
            at = int(empty[0])
            raise AtreeFormatError(
                "cluster %d brick %d holds no voxel, which the strictly increasing "
                "vertex_offset rule forbids" % (cluster, at)
            )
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
        positions = (origin[brick_order].astype(np.float32) + offsets.astype(np.float32) + np.float32(0.5)) * np.float32(lod)
        # The record width is the header's answer, not something this cluster may claim
        # beside it: reading a record at a width the flags never declared lands every field
        # on the wrong bytes and still decodes into plausible vectors (contract 10.71). The
        # old code wrote ``or`` here, which turned a stored zero into the header's own number
        # and made the disagreement invisible.
        stride = int(row["voxel_attribute_stride"])
        want = 4 + (4 if self.has_tangents else 0) + 4 + 4 * self.num_tex_coords
        if stride != want:
            raise AtreeFormatError(
                "cluster %d declares a voxel attribute stride of %d, the header flags make "
                "it %d" % (cluster, stride, want)
            )
        attr_off = int(row["voxel_attribute_offset"])
        if attr_off % stride:
            raise AtreeFormatError(
                "cluster %d voxel attributes start at byte %d, mid record of a %d byte stride"
                % (cluster, attr_off, stride)
            )
        base = attr_off // stride
        # ``vertex_offset`` is a global voxel record index, as the builder writes it, so the
        # first brick of a cluster starts on the cluster's own attribute base. When it did not,
        # this used to subtract the base from every record and hope the result was the local
        # numbering: a repair that could go negative, and a negative index into ``gathered``
        # reads from the end of the array, so a cluster whose stream ran off one end answered
        # with the attributes of a cluster at the other. Now the disagreement is what it is --
        # a file whose two tables do not describe each other -- and it is refused by name.
        first = int(bricks["vertex_offset"][0])
        if first != base:
            raise AtreeFormatError(
                "cluster %d starts at voxel %d but its attribute stream starts at %d"
                % (cluster, first, base)
            )
        local = bricks["vertex_offset"].astype(np.int64) - base
        if brick_count > 1:
            gaps = np.diff(local)
            wrong = np.flatnonzero(gaps != counts[:-1].astype(np.int64))
            if wrong.size:
                at = int(wrong[0])
                raise AtreeFormatError(
                    "cluster %d brick %d starts %d voxels after brick %d, which holds %d"
                    % (cluster, at + 1, int(gaps[at]), at, int(counts[at]))
                )
        inner = np.arange(total, dtype=np.int64) - starts[brick_order]
        # Global record indices, straight off the stored ``vertex_offset``, so the gather below
        # indexes the whole stream the way the file lays it out rather than trusting the base
        # this function just derived from the cluster's own offset field.
        record = bricks["vertex_offset"].astype(np.int64)[brick_order] + inner
        all_attributes = self.voxel_attributes
        limit = int(all_attributes.shape[0])
        if attr_off + total * stride > limit:
            raise AtreeFormatError(
                "cluster %d voxel attribute range [%d, %d) is outside the %d byte stream"
                % (cluster, attr_off, attr_off + total * stride, limit)
            )
        if record.size:
            lowest = int(record.min())
            highest = int(record.max())
            if lowest < 0 or highest >= limit:
                raise AtreeFormatError(
                    "cluster %d voxel records run %d..%d, the attribute array holds %d"
                    % (cluster, lowest, highest, limit)
                )
        gathered = all_attributes[(record * stride)[:, None] + np.arange(stride)[None, :]]
        attrs = self._decode_attributes(gathered, self.decode_infos[int(row["decode_info_index"])])
        per_brick = self._per_brick_material(brick_count, row)
        bounds = np.stack([positions.min(axis=0), positions.max(axis=0)]).astype(np.float32) if total else np.zeros((2, 3), dtype=np.float32)
        return FallbackGeometry(
            cluster=cluster,
            kind="voxel",
            space=self.cluster_space(cluster),
            lod_error=lod,
            positions=positions.astype(np.float32),
            indices=np.zeros(0, dtype=np.uint32),
            # Contract section 3 keeps element_material per element: per triangle for a
            # mesh cluster, per brick for a voxel one. Spreading it over vertices here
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

    def _per_brick_material(self, brick_count: int, row: np.void) -> np.ndarray:
        out = np.zeros(brick_count, dtype=np.uint32)
        ranges = self.material_ranges[
            int(row["first_material_range"]) : int(row["first_material_range"]) + int(row["num_material_ranges"])
        ]
        for entry in ranges:
            first = int(entry["first_element"])
            out[first : first + int(entry["num_elements"])] = np.uint32(entry["material_index"])
        return out

    # -- reporting ------------------------------------------------------------

    def summary(self) -> Dict[str, object]:
        clusters = self.clusters
        flags = clusters["flags"] if clusters.shape[0] else np.zeros(0, dtype="<u4")
        is_voxel = (flags & 1) != 0
        voxel_clusters = int(np.count_nonzero(is_voxel)) if clusters.shape[0] else 0
        mesh_clusters = int(clusters.shape[0]) - voxel_clusters
        voxels = int(sum(int(v) for v in clusters["num_voxels"][is_voxel])) if clusters.shape[0] else 0
        triangles = (
            int(sum(int(v) for v in clusters["num_tris"][~is_voxel])) if clusters.shape[0] else 0
        )
        instances = self.instances
        parts = sorted(set(int(p) for p in instances["part_index"])) if instances.shape[0] else []
        leaf_nodes = int(sum(1 for i in range(self.node_count()) if self.is_leaf(i)))
        return {
            "path": self.path.replace("\\", "/"),
            "backend": "fallback",
            "container_version": self.container_version,
            "format_version": self.format_version,
            "flags": self.flags,
            "compressed": bool(self.flags & FLAG_COMPRESSED),
            "builder_version": self.builder_version,
            "payload_size": self.payload_size,
            "num_materials": self.num_materials,
            "material_names": list(self.material_names),
            "num_tex_coords": self.num_tex_coords,
            "has_tangents": self.has_tangents,
            "has_vertex_colors": self.has_vertex_colors,
            "normal_bits": int(self.normal_bits),
            "uv_bits": int(self.uv_bits),
            "voxel_materials_mask": self.voxel_materials_mask,
            "bounds_min": [float(v) for v in self.bounds_min],
            "bounds_max": [float(v) for v in self.bounds_max],
            "lod_sphere": [float(v) for v in self.lod_sphere],
            "counts": {name: int(value) for name, value in dict(self.counts).items()},
            "nodes": self.node_count(),
            "clusters": int(clusters.shape[0]),
            "voxel_clusters": voxel_clusters,
            "mesh_clusters": mesh_clusters,
            "voxels": voxels,
            "triangles": triangles,
            "bricks": int(self.bricks.shape[0]),
            "instances": int(self.instances.shape[0]),
            "parts": parts,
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
