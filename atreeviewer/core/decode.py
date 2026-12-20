"""Batch decoding of the quantized streams inside a .atree payload.

Every function accepts numpy arrays and returns numpy arrays; none of them
iterate element by element in Python. The scalar spellings
(:func:`octahedron_decode_xy` and :func:`unpack_brick`) accept python ints too,
they just promote to length one arrays.

The reference implementations are ``octahedronDecode`` and ``unpackBrick`` in
``ARP/Source/AssemblyTree/Builder/AssemblyTreeResources.cpp`` and the matching
encoders ``appendNormal``, ``appendTangent``, ``appendColor`` and ``appendUVs`` in
``Encode/AssemblyTreeEncode.cpp``. The widths those encoders use --
``BrickPositionBits``, ``NormalBits``, ``ColorBits``, ``UVBits``, ``MaxUVs`` and the
four ``*Bytes`` record sizes -- are ``constexpr`` in
``AssemblyTreeDefinitions.h``, which is what every bit count named below quotes.
"""

from __future__ import annotations

from typing import List, Optional, Sequence, Tuple

import numpy as np

from .errors import AtreeFormatError

BRICK_POSITION_BITS = 19
BRICK_GRID = 4
BRICK_GRID_BITS = 64
# Bits in a flattened (brick, bit) index; log2(BRICK_GRID_BITS).
BRICK_FLAT_BITS = 6
_POS_MASK = np.uint32((1 << BRICK_POSITION_BITS) - 1)
_POS_SIGN = np.int64(1 << (BRICK_POSITION_BITS - 1))
_NORMAL_BITS_DEFAULT = 8
# ``NormalBits = 8`` in ``AssemblyTreeDefinitions.h``, and ``NormalBytes = 4``:
# the record holds the two octahedral coordinates in the first two u8 lanes and
# two padding bytes, so 8 is the widest quantum the stored pair can carry.
_NORMAL_BITS_MAX = 8

_U16_MAX = 65535.0


def _as_1d(values, dtype):
    # type: (object, object) -> np.ndarray
    arr = np.asarray(values, dtype=dtype)
    if arr.ndim == 0:
        arr = arr.reshape(1)
    return np.ascontiguousarray(arr)


def bitreverse32(value):
    # type: (object) -> np.ndarray
    """Reverse the bit order of each uint32, matching the builder's ``reverseBits``.

    ``reverseBits`` is ``Utils/MonteCarlo.h``; ``unpackBrick`` calls it on both
    ``voxelMask`` words and ``AssemblyTreeEncode.cpp`` calls it on both when
    writing them, which is why the two halves need the same treatment here.
    """
    x = _as_1d(value, np.uint32)
    x = ((x >> 1) & np.uint32(0x55555555)) | ((x & np.uint32(0x55555555)) << 1)
    x = ((x >> 2) & np.uint32(0x33333333)) | ((x & np.uint32(0x33333333)) << 2)
    x = ((x >> 4) & np.uint32(0x0F0F0F0F)) | ((x & np.uint32(0x0F0F0F0F)) << 4)
    x = ((x >> 8) & np.uint32(0x00FF00FF)) | ((x & np.uint32(0x00FF00FF)) << 8)
    x = ((x >> 16) & np.uint32(0x0000FFFF)) | ((x & np.uint32(0x0000FFFF)) << 16)
    return x


def brick_voxel_mask64(mask0, mask1):
    # type: (object, object) -> np.ndarray
    """Rebuild the 64 bit occupancy mask from the two stored words.

    ``PackedBrick`` states the layout: "voxelMask is the occupancy mask
    bit-reversed: [0] holds bits 63..32 and [1] bits 31..0, each reversed". So the
    reversed ``mask0`` is the *high* half, exactly as ``unpackBrick`` reassembles it.
    """
    m0 = bitreverse32(mask0).astype(np.uint64)
    m1 = bitreverse32(mask1).astype(np.uint64)
    return (m0 << np.uint64(32)) | m1


def _sign_extend19(value):
    # type: (np.ndarray) -> np.ndarray
    """Sign-extend a 19 bit field, the ``brick.position`` step of ``unpackBrick``.

    The builder shifts left by ``32 - BrickPositionBits`` and arithmetically shifts
    back; widening to int64 and subtracting the range gives the same 19 bit
    signed value.
    """
    wide = value.astype(np.int64)
    return np.where(wide >= _POS_SIGN, wide - (2 * _POS_SIGN), wide).astype(np.int32)


def brick_fields(mask0, mask1, pm0, pm1):
    # type: (object, object, object, object) -> Tuple[np.ndarray, np.ndarray, np.ndarray, np.ndarray, np.ndarray, np.ndarray]
    """Full batched brick unpack.

    Returns ``(origin, block_max, voxel_offsets, brick_index, voxel_counts, mask)``
    where ``voxel_offsets`` and ``brick_index`` are the flattened per voxel
    forms in storage order -- brick order, then ascending mask bit -- which is also
    the order the representation's records occupy in the shared attribute stream
    (:func:`voxel_attribute_rows` turns that order into row numbers). This is the
    internal workhorse; :func:`unpack_brick` is the contract facing wrapper around it.
    """
    low = _as_1d(pm0, np.uint32)
    high = _as_1d(pm1, np.uint32)
    if low.shape != high.shape:
        raise AtreeFormatError("brick position_and_max arrays must have equal length")

    # ``PackedBrick`` in ``AssemblyTreeResources.h`` describes ``positionAndMax`` as
    # "UE's PositionAndBrickMax: max x, y, z minus one in 2 bits each, then x, y, z
    # in 19 bits each, signed", i.e. 2 + 19 * 3 = 59 used bits of the two words.
    # The shifts below are that sentence, and they are ``unpackBrick``'s shifts
    # value for value: ``low`` carries the three 2 bit maxima at 0..5 and x at 6..24,
    # y straddles the words (low 25..31 then high 0..11) and z is high 12..30.
    block_max = np.empty(low.shape + (3,), dtype=np.int32)
    block_max[..., 0] = (low & np.uint32(3)).astype(np.int32) + 1
    block_max[..., 1] = ((low >> 2) & np.uint32(3)).astype(np.int32) + 1
    block_max[..., 2] = ((low >> 4) & np.uint32(3)).astype(np.int32) + 1

    x = (low >> 6) & _POS_MASK
    y = ((low >> 25) | (high << 7)) & _POS_MASK
    z = (high >> 12) & _POS_MASK
    origin = np.empty(low.shape + (3,), dtype=np.int32)
    origin[..., 0] = _sign_extend19(x)
    origin[..., 1] = _sign_extend19(y)
    origin[..., 2] = _sign_extend19(z)

    mask = brick_voxel_mask64(mask0, mask1)
    offsets, brick_index, counts = brick_voxels(mask)
    return origin, block_max, offsets, brick_index, counts, mask


def unpack_brick(mask0, mask1, pm0, pm1):
    # type: (object, object, object, object) -> Tuple[np.ndarray, np.ndarray, np.ndarray]
    """Unpack one or many packed bricks.

    Returns ``(origin, block_max, voxel_offsets)``.

    For a single brick (python scalars) the shapes are ``origin`` (3,) int32,
    ``block_max`` (3,) int32 and ``voxel_offsets`` (K, 3) uint8, matching the
    C++ ``UnpackedBrick``.

    For arrays of N bricks ``origin`` and ``block_max`` become (N, 3) and
    ``voxel_offsets`` becomes the concatenation of every brick's offsets in
    brick order and ascending mask bit order, shape (K_total, 3). That flat form
    is exactly the order the voxels occupy in the representation's slice of the
    shared attribute stream, which is why no per brick padding exists:
    ``PackedBrick`` says "the vertex offset is the index, relative to the
    representation's first voxel in attributes, of the brick's first voxel; the
    voxels follow in mask order" (``AssemblyTreeResources.h:129-131``), and the
    brick builder walks ``i`` from 0 to 63 with ``x = i % 4``, ``y = i / 4 % 4``,
    ``z = i / 16``, setting bit ``i`` and appending that voxel's attributes in the
    same loop, having opened each brick with ``brick.vertexOffset =
    newVertices.num()`` (``Representation.cpp:582``) -- the number of voxels this
    representation has already emitted. So the first brick of a voxel representation
    carries 0, and a caller that wants the row inside the stream has to add the
    representation's own base: see :func:`voxel_attribute_rows`. Bricks themselves
    are stored by strictly increasing ``vertex_offset``, and mesh and voxel
    representations are appended to one stream in representation order
    (``Encode/AssemblyTreeEncode.cpp:696`` and ``:725``), which is the order the encoder
    walks the tree -- "every part's mesh and fine to coarse voxel levels, then the internal
    nodes' own levels", with the table row set to that walk position
    (``Encode/AssemblyTreeEncode.cpp:565-567``, ``:668`` and ``:747``). A leaf's mesh row therefore
    precedes its own voxel levels inside the stream, and the base is what separates them.
    None of this orders representations: inside one node the ladder is named by
    ``lod_error``, never by a place in an array. Use :func:`brick_fields` when the
    per brick counts and the owning brick of every voxel are also needed.
    """
    origin, block_max, offsets, _brick_index, _counts, _mask = brick_fields(
        mask0, mask1, pm0, pm1
    )
    scalar = (
        np.ndim(mask0) == 0
        and np.ndim(mask1) == 0
        and np.ndim(pm0) == 0
        and np.ndim(pm1) == 0
    )
    if scalar:
        return origin[0], block_max[0], offsets
    return origin, block_max, offsets


def occupancy_grid(mask64):
    # type: (object) -> np.ndarray
    """(N, 64) bool grid of occupied voxels, bit order ``x | y << 2 | z << 4``.

    That spelling is ``UnpackedBrick``'s own comment on ``voxelMask``: "Bit
    (x | y << 2 | z << 4) set for each voxel", with the axes 0..3 of a 4x4x4 brick.
    """
    masks = _as_1d(mask64, np.uint64)
    bits = np.arange(BRICK_GRID_BITS, dtype=np.uint64)
    return ((masks[:, None] >> bits[None, :]) & np.uint64(1)).astype(bool)


def unpack_brick_mask(mask0, mask1):
    # type: (object, object) -> np.ndarray
    """(N, 64) bool occupancy grid straight from the two packed mask words."""
    return occupancy_grid(brick_voxel_mask64(mask0, mask1))


def brick_voxel_counts(mask):
    # type: (object) -> np.ndarray
    """Number of occupied voxels per 64 bit occupancy mask, int32."""
    return occupancy_grid(mask).sum(axis=1).astype(np.int32)


def brick_voxels(mask):
    # type: (object) -> Tuple[np.ndarray, np.ndarray, np.ndarray]
    """Expand occupancy masks into ``(voxel_offsets, brick_index, voxel_counts)``.

    ``voxel_offsets`` is (K_total, 3) uint8 with the offsets inside each brick,
    ordered by brick then by ascending mask bit, which is the storage order of the
    representation's records in the shared attribute stream (see
    :func:`unpack_brick` for the builder sentence this mirrors). ``brick_index`` is
    (K_total,) int64 mapping each voxel back to
    its brick. Both arrays are one row per set bit of ``mask``, so a caller that
    needs the coarsest or finest level of a node has to ask the resource: ordering
    voxels within one representation says nothing about ordering representations.
    """
    occupied = occupancy_grid(mask)
    flat = np.flatnonzero(occupied.reshape(-1))
    brick_index = flat >> BRICK_FLAT_BITS
    bit_index = (flat & np.int64(BRICK_GRID_BITS - 1)).astype(np.uint8)
    offsets = np.empty((bit_index.size, 3), dtype=np.uint8)
    offsets[:, 0] = bit_index & np.uint8(3)
    offsets[:, 1] = (bit_index >> 2) & np.uint8(3)
    offsets[:, 2] = (bit_index >> 4) & np.uint8(3)
    counts = occupied.sum(axis=1).astype(np.int32)
    return offsets, brick_index, counts


def voxel_attribute_rows(vertex_offset, voxel_counts, attribute_base=0):
    # type: (object, object, int) -> np.ndarray
    """Absolute row of the shared attribute stream for every voxel of a representation.

    ``vertex_offset`` is the ``PackedBrick`` column of the representation's bricks, in
    stored order, and ``voxel_counts`` is the per brick occupancy count of those same
    bricks in the same order (:func:`brick_fields` answers it as its fifth value).
    ``attribute_base`` is ``attribute_offset // attribute_stride`` of the representation
    record, the row its first voxel sits on: format 5 makes ``vertexOffset`` relative
    to that row rather than being a global index into the stream, so the base is what
    a caller must add. The result is int64, (K_total,), in the flattened order of
    :func:`brick_voxels` -- so a representation whose offsets are the running total of
    its own brick counts, which is what the builder writes, answers ``base + arange``.
    """
    offsets = _as_1d(vertex_offset, np.int64)
    counts = _as_1d(voxel_counts, np.int64)
    if offsets.shape != counts.shape:
        raise AtreeFormatError("brick vertex offset and count arrays must have equal length")
    total = int(counts.sum())
    if total == 0:
        return np.zeros(0, dtype=np.int64)
    if np.any(counts < 0) or np.any(offsets < 0):
        raise AtreeFormatError("brick vertex offsets and counts must be non negative")
    first_of_brick = counts.cumsum() - counts
    rank = np.arange(total, dtype=np.int64) - np.repeat(first_of_brick, counts)
    return np.repeat(offsets + np.int64(int(attribute_base)), counts) + rank


def decode_uv_range(scale, bias, uv_bits=16):
    # type: (Sequence[float], Sequence[float], int) -> Tuple[np.ndarray, np.ndarray]
    """Inclusive ``(low, high)`` float32 UV span for one axis pair of one set."""
    s = np.asarray(scale, dtype=np.float32).reshape(2)
    b = np.asarray(bias, dtype=np.float32).reshape(2)
    top = np.float32((1 << int(uv_bits)) - 1)
    return b, b + s * top


def octahedron_decode_xy(x, y, bits=_NORMAL_BITS_DEFAULT):
    # type: (object, object, int) -> np.ndarray
    """Decode octahedral normal coordinates, returning (N, 3) float32 unit vectors.

    ``x`` and ``y`` hold the quantized coordinates, each in ``0 .. (1 << bits)-1``.
    The implementation mirrors ``octahedronDecode`` in the builder: map to
    [-1, 1], recover z, fold the octahedron back out, normalize.
    """
    qx = _as_1d(x, np.float32)
    qy = _as_1d(y, np.float32)
    if qx.shape != qy.shape:
        raise AtreeFormatError("octahedral x and y must have matching shapes")
    if bits < 1 or bits > _NORMAL_BITS_MAX:
        # The record stores the pair as two u8 lanes, so bits beyond 8 cannot be
        # represented no matter what a header claims; container.Header.validate
        # refuses such a file, and this guard keeps a direct caller from silently
        # dividing by a quantum the data was never written in.
        raise AtreeFormatError(
            "octahedral bit count out of range 1..%d: %d" % (_NORMAL_BITS_MAX, bits)
        )
    quant_max = np.float32((1 << int(bits)) - 1)
    scale = np.float32(2.0) / quant_max

    fx = qx * scale - np.float32(1.0)
    fy = qy * scale - np.float32(1.0)
    fz = np.float32(1.0) - np.abs(fx) - np.abs(fy)
    t = np.clip(-fz, np.float32(0.0), np.float32(1.0))
    fx = np.where(fx >= 0, fx - t, fx + t)
    fy = np.where(fy >= 0, fy - t, fy + t)

    out = np.empty(fx.shape + (3,), dtype=np.float32)
    out[..., 0] = fx
    out[..., 1] = fy
    out[..., 2] = fz
    length = np.sqrt((out * out).sum(axis=-1))
    length = np.where(length > np.float32(1e-12), length, np.float32(1.0))
    out /= length[..., None]
    return out


def tangent_w_from_flag(flag):
    # type: (object) -> np.ndarray
    """Sign of the bitangent from the record's third byte.

    ``appendTangent`` writes that byte as ``tangent.w < 0.0f ? 0u : 0xFFu``
    (``AssemblyTreeDefinitions.h`` calls it "one byte holding the sign of
    TangentY"), so 0xFF means ``w >= 0`` and anything else means ``w < 0``.
    """
    raw = _as_1d(flag, np.uint8)
    return np.where(raw == np.uint8(0xFF), np.float32(1.0), np.float32(-1.0))


def decode_tangents(tangent_bytes, bits=_NORMAL_BITS_DEFAULT):
    # type: (np.ndarray, int) -> np.ndarray
    """(N, 4) float32 tangents from the (N, 3) uint8 tangent records.

    ``TangentBytes`` is 4: two octahedral coordinates, the sign byte above and one
    padding byte. The structured view built by
    :func:`atreeviewer.core.container.attribute_dtype` names the first three of
    those four bytes ``tangent``, which is what ``arr`` holds here.
    """
    arr = np.asarray(tangent_bytes)
    if arr.ndim != 2 or arr.shape[1] < 3:
        raise AtreeFormatError("tangent records must be (N, 3) bytes")
    xyz = octahedron_decode_xy(arr[:, 0], arr[:, 1], bits)
    out = np.empty((xyz.shape[0], 4), dtype=np.float32)
    out[:, :3] = xyz
    out[:, 3] = tangent_w_from_flag(arr[:, 2])
    return out


def rgba8_to_float32(color_bytes):
    # type: (np.ndarray) -> np.ndarray
    """Normalize packed RGBA8 records to (N, 4) float32 in 0..1.

    ``ColorBits`` is 8 "per channel regardless of the normal precision", and for a
    voxel ``AssemblyTreeDefinitions.h:27-29`` states that "the alpha channel carries
    the NDF anisotropy (or the coverage when opacity voxels are enabled)". This function
    only normalizes the four bytes; what the fourth lane means is the caller's
    question, and for a voxel it is not opacity by default.

    ``appendColor`` runs for every record of either representation type, so a field
    reaching here exists whether or not the asset declares colors; the ``hasColors``
    flag only says whether the source supplied it or the builder wrote white
    (``Encode/AssemblyTreeEncode.cpp:709`` and ``:738``).
    """
    arr = np.asarray(color_bytes, dtype=np.uint8)
    if arr.ndim != 2 or arr.shape[1] != 4:
        raise AtreeFormatError("color records must be (N, 4) bytes")
    return arr.astype(np.float32) * np.float32(1.0 / 255.0)


def dequantize_uvs(quantized, scale, bias):
    # type: (np.ndarray, np.ndarray, np.ndarray) -> np.ndarray
    """``uv = bias + q * scale`` for one UV set; q is (N, 2) uint16."""
    q = np.asarray(quantized, dtype=np.float32)
    s = np.asarray(scale, dtype=np.float32).reshape(2)
    b = np.asarray(bias, dtype=np.float32).reshape(2)
    return q * s + b


def decode_attributes(
    records,  # type: np.ndarray
    uv_scale,  # type: np.ndarray
    uv_bias,  # type: np.ndarray
    num_tex_coords,  # type: int
    has_tangents,  # type: bool
    has_colors,  # type: bool
    normal_bits=_NORMAL_BITS_DEFAULT,  # type: int
):
    # type: (...) -> Tuple[np.ndarray, Optional[np.ndarray], Optional[np.ndarray], List[np.ndarray]]
    """Split one strided attribute record array into decoded channels.

    ``records`` is a structured view produced by
    :func:`atreeviewer.core.container.attribute_dtype`; ``uv_scale`` and
    ``uv_bias`` are the (4, 2) halves of the representation decode info.
    Returns ``(normals, tangents, colors, uv_sets)``.

    The stream is shared by both representation types, so the record layout is the same
    for a mesh vertex and a voxel: normal, optional tangent, color, UVs. ``has_colors``
    therefore does not select a layout here, it selects whether the color field is
    reported as a channel of the geometry -- a mesh of an asset that set
    ``hasVertexColors`` off holds the white the builder substituted for its source
    colors, and returning that as a vertex color would tell a renderer to tint its
    surface with nothing.
    """
    if "normal" not in records.dtype.names:
        raise AtreeFormatError("attribute records carry no normal field")
    normals = octahedron_decode_xy(
        np.ascontiguousarray(records["normal"][:, 0]),
        np.ascontiguousarray(records["normal"][:, 1]),
        normal_bits,
    )
    tangents = None
    if has_tangents and "tangent" in records.dtype.names:
        # ``appendTangent`` quantizes the pair with the format's own ``NormalBits``,
        # so its width is a property of the record rather than of the ``normalBits``
        # header field. Passing ``normal_bits`` here would rescale a field the
        # builder never wrote at that width.
        tangents = decode_tangents(records["tangent"])
    colors = None
    if has_colors and "color" in records.dtype.names:
        colors = rgba8_to_float32(records["color"])
    uv_sets = []  # type: List[np.ndarray]
    for index in range(int(num_tex_coords)):
        name = "uv%d" % index
        if name not in records.dtype.names:
            break
        uv_sets.append(
            dequantize_uvs(records[name], uv_scale[index], uv_bias[index])
        )
    return normals, tangents, colors, uv_sets


def voxel_centers(origin, brick_index, offsets, lod_error):
    # type: (np.ndarray, np.ndarray, np.ndarray, float) -> np.ndarray
    """Voxel centres: ``(brick_origin + offset + 0.5) * lod_error``.

    These are coordinates in the representation's own space -- local for a leaf's
    levels, assembly for a branch proxy (``core.model`` module docstring) -- so they
    are the ``positions`` a ``Geometry`` carries, not world positions. The node
    transform is what moves them, and ``+ 0.5`` is the cell centre because a stored
    grid coordinate names the corner of a ``lod_error`` wide cell.

    No representation base belongs here, unlike in :func:`voxel_attribute_rows`: a
    brick origin is already an absolute grid coordinate, while a brick's vertex offset
    is relative to the representation, so only the attribute rows need the base.
    """
    base = origin[brick_index].astype(np.float32) + offsets.astype(np.float32)
    base += np.float32(0.5)
    return base * np.float32(lod_error)


def element_material_from_ranges(ranges, element_count, num_materials=None):
    # type: (np.ndarray, int, Optional[int]) -> np.ndarray
    """Expand per representation material ranges into one uint32 id per element.

    ``ranges`` is the slice of the material_range array that belongs to one
    representation; ``first_element`` and ``num_elements`` are relative to that
    representation's first triangle or brick. A representation with no ranges yields all
    zeros, otherwise the ranges must tile the element count exactly.

    ``num_materials`` is the size of the material table. When it is given, an id
    outside it is refused: such a run has no name and no parameters, and letting it
    through loses the entry in ``representation_summary`` and misaligns the material editor
    instead of reporting the contradiction.
    """
    total = int(element_count)
    limit = None if num_materials is None else int(num_materials)
    out = np.zeros(total, dtype=np.uint32)
    if total == 0 or len(ranges) == 0:
        return out
    cursor = 0
    for start, length, material in ranges:
        first = int(start)
        count = int(length)
        material = int(material)
        if limit is not None and (material < 0 or material >= limit):
            raise AtreeFormatError(
                "material range at element %d names material %d, the material table "
                "has %d entries" % (first, material, limit)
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
