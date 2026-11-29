"""Synthetic .atree writer used by the ATreeViewer self tests.

Owner: dev4. This module is deliberately self contained: it imports only the
standard library and numpy, never ``atreeviewer.core``, so it stays usable while
the real parser lives on another branch and it doubles as an independent
cross check of contract section 2 (this writer and dev1's reader must agree on
every byte).

What the generator can express:

* the 240 byte header with all twelve array counts;
* any material table (>= 3 materials, NUL terminated blob padded to 4 bytes);
* mesh clusters with tangents, vertex colors and up to four UV sets, so the
  attribute stride formula 4 + 4*tangents + 4*colors + 4*uvs is exercised;
* voxel clusters made of packed 4x4x4 bricks, including sparse masks, fully
  occupied masks, blockMax combinations from 1 to 4 and brick positions that
  cross the 19 bit sign boundary and the two word split of the Y component;
* part space voxel level chains with increasing lod_error and assembly space
  proxies owned by BVH internal nodes;
* leaf instances with rotation plus anisotropic scale;
* multi segment material ranges for both meshes and voxels;
* non trivial uv bias/scale decode infos;
* payload either raw (flags 0) or lz4 frame compressed when lz4 is importable.

Public entry points:

    write_default_asset(path, compress=False) -> dict
    write_torture_asset(path, compress=False) -> dict
    read_back(path) -> dict          # independent minimal parser
    verify_written(path, manifest)   # raises AssertionError with ASCII text
"""

from __future__ import annotations

import os
import struct
from typing import Dict, Iterable, List, Optional, Sequence, Tuple

import numpy as np

MAGIC = b"ATRE"
CONTAINER_VERSION = 2
FORMAT_VERSION = 3
FLAG_COMPRESSED = 1
HEADER_SIZE = 240

BRICK_SIZE = 4
VOXELS_PER_BRICK = 64
BRICK_POSITION_BITS = 19
POSITION_MASK = (1 << BRICK_POSITION_BITS) - 1
SIGN_SHIFT = 32 - BRICK_POSITION_BITS
K_INVALID_INDEX = np.uint32(0xFFFFFFFF)
K_ROOT_PARENT_LOD_ERROR = np.float32(1e10)
CLUSTER_FLAG_VOXEL = 1
NORMAL_BITS = 8
UV_BITS = 16
MAX_UVS = 4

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
    [
        ("part_index", "<u4"),
        ("transform", "<f4", (3, 4)),
        ("max_scale", "<f4"),
    ],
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
    ],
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

for _name, _dtype, _size in (
    ("instance", INSTANCE_DTYPE, 56),
    ("node", NODE_DTYPE, 76),
    ("cluster", CLUSTER_DTYPE, 64),
    ("material_range", MATERIAL_RANGE_DTYPE, 12),
    ("decode_info", DECODE_INFO_DTYPE, 64),
    ("brick", BRICK_DTYPE, 20),
):
    if _dtype.itemsize != _size:
        raise RuntimeError(
            "%s dtype is %d bytes, contract section 2 requires %d"
            % (_name, _dtype.itemsize, _size)
        )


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
    def __init__(
        self,
        positions: Sequence[Sequence[float]],
        triangles: Sequence[Sequence[int]],
        material_per_tri: Sequence[int],
        part_index: int = 0,
    ) -> None:
        self.positions = np.asarray(positions, dtype=np.float32).reshape(-1, 3)
        self.triangles = np.asarray(triangles, dtype=np.uint32).reshape(-1, 3)
        self.material_per_tri = [int(m) for m in material_per_tri]
        self.part_index = int(part_index)
        if len(self.material_per_tri) != len(self.triangles):
            raise ValueError("material_per_tri must name a material for every triangle")


class VoxelSpec(object):
    def __init__(self, lod_error: float, bricks: Sequence[BrickSpec]) -> None:
        if lod_error <= 0.0:
            raise ValueError("a voxel cluster needs lod_error > 0")
        self.lod_error = float(lod_error)
        self.bricks = list(bricks)
        if not self.bricks:
            raise ValueError("a voxel cluster needs at least one brick")


# -----------------------------------------------------------------------------
# builder
# -----------------------------------------------------------------------------


class AtreeBuilder(object):
    """Accumulates the twelve payload arrays and writes a valid container."""

    def __init__(
        self,
        num_tex_coords: int = 4,
        has_tangents: bool = True,
        has_vertex_colors: bool = True,
        builder_version: str = "ATreeViewer synthetic builder 0.1",
        voxel_ndf: int = 1,
        normal_precision: int = -1,
    ) -> None:
        if not (0 <= num_tex_coords <= MAX_UVS):
            raise ValueError("num_tex_coords must be in 0..4")
        self.num_tex_coords = int(num_tex_coords)
        self.has_tangents = bool(has_tangents)
        self.has_vertex_colors = bool(has_vertex_colors)
        self.builder_version = builder_version
        self.voxel_ndf = int(voxel_ndf)
        self.normal_precision = int(normal_precision)

        self.material_names: List[str] = []
        self.instances: List[Dict[str, object]] = []
        self.parts: List[Dict[str, object]] = []
        self.nodes: List[Dict[str, object]] = []
        self.mesh_specs: List[Optional[MeshSpec]] = []
        self.voxel_specs: List[Optional[VoxelSpec]] = []
        self.cluster_space: List[str] = []
        self._next_node_index = 0

    # -- table growth ---------------------------------------------------------

    def add_material(self, name: str) -> int:
        if any(ord(ch) > 127 for ch in name):
            raise ValueError("material names must be ASCII")
        if "\0" in name:
            raise ValueError("material names must not contain NUL")
        self.material_names.append(name)
        return len(self.material_names) - 1

    def add_mesh_cluster(self, spec: MeshSpec, space: str = "part") -> int:
        self.mesh_specs.append(spec)
        self.voxel_specs.append(None)
        self.cluster_space.append(space)
        return len(self.mesh_specs) - 1

    def add_voxel_cluster(self, spec: VoxelSpec, space: str = "part") -> int:
        self.mesh_specs.append(None)
        self.voxel_specs.append(spec)
        self.cluster_space.append(space)
        return len(self.mesh_specs) - 1

    def add_part(self, mesh_cluster: int, voxel_clusters: Sequence[int]) -> int:
        self.parts.append({"mesh_cluster": int(mesh_cluster), "voxel_clusters": [int(v) for v in voxel_clusters]})
        return len(self.parts) - 1

    def add_instance(self, part_index: int, transform: Sequence[Sequence[float]]) -> int:
        matrix = np.asarray(transform, dtype=np.float32).reshape(3, 4)
        scales = np.sqrt(np.sum(np.asarray(matrix[:, :3], dtype=np.float64) ** 2, axis=0))
        self.instances.append({"part_index": int(part_index), "transform": matrix, "max_scale": float(scales.max())})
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
            "mesh_cluster_index": K_INVALID_INDEX,
            "voxel_clusters": [],
        }
        node.update(kwargs)
        index = len(self.nodes)
        node["index"] = index
        self.nodes.append(node)
        return index

    # -- derived geometry -----------------------------------------------------

    def world_positions(self, cluster: int) -> np.ndarray:
        """Cluster points expressed in assembly space."""
        mesh = self.mesh_specs[cluster]
        if mesh is not None:
            part = self.parts[mesh.part_index]
            users = [n for n in self.nodes if n["mesh_cluster_index"] == cluster]
            points = []
            for node in users:
                inst = self.instances[int(node["instance_index"])]
                points.append(transform_points(inst["transform"], mesh.positions))
            if not points:
                points = [mesh.positions.copy()]
            return np.concatenate(points, axis=0)
        spec = self.voxel_specs[cluster]
        centers = voxel_centers(spec)
        if self.cluster_space[cluster] == "part":
            users = [n for n in self.nodes if cluster in [int(c) for c in n["voxel_clusters"]]]
            if users:
                inst = self.instances[int(users[0]["instance_index"])]
                return transform_points(inst["transform"], centers)
        return centers

    # -- serialization --------------------------------------------------------

    def mesh_attribute_stride(self) -> int:
        return 4 + (4 if self.has_tangents else 0) + (4 if self.has_vertex_colors else 0) + 4 * self.num_tex_coords

    def voxel_attribute_stride(self) -> int:
        return 4 + (4 if self.has_tangents else 0) + 4 + 4 * self.num_tex_coords

    def pack(self) -> Dict[str, np.ndarray]:
        arrays = _EmptyArrays()
        arrays.material_blob = pack_material_names(self.material_names)
        instance_rows = []
        for inst in self.instances:
            row = np.zeros(1, dtype=INSTANCE_DTYPE)
            row["part_index"] = np.uint32(inst["part_index"])
            row["transform"][0] = inst["transform"]
            row["max_scale"] = np.float32(inst["max_scale"])
            instance_rows.append(row)
        arrays.instances = _stack(instance_rows, INSTANCE_DTYPE)

        # Clusters, decode infos and material ranges are written in cluster order.
        cluster_rows = []
        decode_rows = []
        material_range_rows = []
        mesh_positions = []
        mesh_indices = []
        mesh_attributes = bytearray()
        bricks = []
        voxel_attributes = bytearray()
        expected: Dict[str, object] = {"bricks": [], "attributes": [], "uvs": []}

        mesh_stride = self.mesh_attribute_stride()
        voxel_stride = self.voxel_attribute_stride()
        global_voxel = 0
        global_vert = 0

        for cluster_index, (mesh, voxels) in enumerate(zip(self.mesh_specs, self.voxel_specs)):
            row = np.zeros(1, dtype=CLUSTER_DTYPE)
            decode = np.zeros(1, dtype=DECODE_INFO_DTYPE)
            bias, scale = _decode_info_for(cluster_index, self.num_tex_coords)
            decode["uv_bias"][0] = bias
            decode["uv_scale"][0] = scale
            row["decode_info_index"] = np.uint32(cluster_index)

            first_range = len(material_range_rows)
            if mesh is not None:
                ranges = _runs_from_elements(mesh.material_per_tri)
                for first, count, material in ranges:
                    rr = np.zeros(1, dtype=MATERIAL_RANGE_DTYPE)
                    rr["first_element"] = np.uint32(first)
                    rr["num_elements"] = np.uint32(count)
                    rr["material_index"] = np.uint32(material)
                    material_range_rows.append(rr)
                row["flags"] = np.uint32(0)
                row["lod_error"] = np.float32(0.0)
                row["num_verts"] = np.uint32(len(mesh.positions))
                row["position_offset"] = np.uint32(global_vert)
                row["num_tris"] = np.uint32(len(mesh.triangles))
                row["index_offset"] = np.uint32(int(mesh_indices_size(mesh_indices)))
                row["attribute_offset"] = np.uint32(len(mesh_attributes))
                row["attribute_stride"] = np.uint32(mesh_stride)
                mesh_positions.append(mesh.positions)
                # Indices are stored local to the cluster, as the builder does.
                mesh_indices.append(np.asarray(mesh.triangles, dtype=np.uint32).reshape(-1))
                for vert_index in range(len(mesh.positions)):
                    chunk = self._encode_vertex_attributes(
                        mesh.positions[vert_index], cluster_index, vert_index, bias, scale, kind="mesh"
                    )
                    if len(chunk) != mesh_stride:
                        raise RuntimeError("mesh attribute record is %d bytes, stride is %d" % (len(chunk), mesh_stride))
                    mesh_attributes.extend(chunk)
                    if vert_index == 0:
                        expected["attributes"].append(
                            {
                                "cluster": cluster_index,
                                "kind": "mesh",
                                "stride": mesh_stride,
                                "index": int(global_vert),
                                "bytes": bytes(chunk),
                                "offset": int(row["attribute_offset"][0]),
                            }
                        )
                expected["uvs"].append(
                    {
                        "cluster": cluster_index,
                        "kind": "mesh",
                        "bias": bias.tolist(),
                        "scale": scale.tolist(),
                    }
                )
                global_vert += len(mesh.positions)
            else:
                ranges = _runs_from_elements([b.material for b in voxels.bricks])
                for first, count, material in ranges:
                    rr = np.zeros(1, dtype=MATERIAL_RANGE_DTYPE)
                    rr["first_element"] = np.uint32(first)
                    rr["num_elements"] = np.uint32(count)
                    rr["material_index"] = np.uint32(material)
                    material_range_rows.append(rr)
                row["flags"] = np.uint32(CLUSTER_FLAG_VOXEL)
                row["lod_error"] = np.float32(voxels.lod_error)
                row["brick_offset"] = np.uint32(len(bricks))
                row["num_bricks"] = np.uint32(len(voxels.bricks))
                row["voxel_attribute_offset"] = np.uint32(len(voxel_attributes))
                row["voxel_attribute_stride"] = np.uint32(voxel_stride)
                row["num_voxels"] = np.uint32(sum(bin(b.mask).count("1") for b in voxels.bricks))
                first_voxel = global_voxel
                brick_first_record = {}
                for brick_index, brick in enumerate(voxels.bricks):
                    brick_first_record[brick_index] = first_voxel + _brick_prefix(voxels.bricks, brick_index)
                for brick_index, brick in enumerate(voxels.bricks):
                    vertex_offset = brick_first_record[brick_index]
                    words = pack_brick(brick.mask, brick.position, brick.block_max, vertex_offset)
                    brow = np.zeros(1, dtype=BRICK_DTYPE)
                    brow["voxel_mask"][0] = np.array([words[0], words[1]], dtype=np.uint32)
                    brow["position_and_max"][0] = np.array([words[2], words[3]], dtype=np.uint32)
                    brow["vertex_offset"] = np.uint32(words[4])
                    bricks.append(brow)
                    expected["bricks"].append(
                        {
                            "cluster": cluster_index,
                            "brick_offset": int(row["brick_offset"][0]) + brick_index,
                            "words": words,
                            "position": brick.position,
                            "block_max": brick.block_max,
                            "mask": brick.mask,
                            "vertex_offset": vertex_offset,
                            "offsets": list(brick.ordered_offsets),
                            "lod_error": float(voxels.lod_error),
                            "space": self.cluster_space[cluster_index],
                        }
                    )
                for brick_index, brick in enumerate(voxels.bricks):
                    base = brick_first_record[brick_index]
                    for slot, offset in enumerate(brick.ordered_offsets):
                        center = np.array(
                            [
                                (brick.position[0] + offset[0] + 0.5) * voxels.lod_error,
                                (brick.position[1] + offset[1] + 0.5) * voxels.lod_error,
                                (brick.position[2] + offset[2] + 0.5) * voxels.lod_error,
                            ],
                            dtype=np.float32,
                        )
                        chunk = self._encode_vertex_attributes(
                            center, cluster_index, base + slot, bias, scale, kind="voxel"
                        )
                        if len(chunk) != voxel_stride:
                            raise RuntimeError(
                                "voxel attribute record is %d bytes, stride is %d" % (len(chunk), voxel_stride)
                            )
                        voxel_attributes.extend(chunk)
                        if brick_index == 0 and slot == 0:
                            expected["attributes"].append(
                                {
                                    "cluster": cluster_index,
                                    "kind": "voxel",
                                    "stride": voxel_stride,
                                    "index": base,
                                    "bytes": bytes(chunk),
                                    "offset": int(row["voxel_attribute_offset"][0])
                                    + (base - first_voxel) * voxel_stride,
                                }
                            )
                expected["uvs"].append(
                    {
                        "cluster": cluster_index,
                        "kind": "voxel",
                        "bias": bias.tolist(),
                        "scale": scale.tolist(),
                    }
                )
                global_voxel += sum(bin(b.mask).count("1") for b in voxels.bricks)

            row["first_material_range"] = np.uint32(first_range)
            row["num_material_ranges"] = np.uint32(len(ranges))
            decode_rows.append(decode)
            cluster_rows.append(row)

        arrays.clusters = _stack(cluster_rows, CLUSTER_DTYPE)
        arrays.decode_infos = _stack(decode_rows, DECODE_INFO_DTYPE)
        arrays.material_ranges = _stack(material_range_rows, MATERIAL_RANGE_DTYPE)
        arrays.bricks = _stack(bricks, BRICK_DTYPE)
        arrays.mesh_positions = (
            np.concatenate(mesh_positions, axis=0) if mesh_positions else np.zeros((0, 3), dtype=np.float32)
        )
        arrays.mesh_indices = (
            np.concatenate(mesh_indices, axis=0) if mesh_indices else np.zeros(0, dtype=np.uint32)
        )
        arrays.mesh_attributes = np.frombuffer(bytes(mesh_attributes), dtype=np.uint8)
        arrays.voxel_attributes = np.frombuffer(bytes(voxel_attributes), dtype=np.uint8)

        # Nodes last: their voxel index list needs the final cluster indices.
        voxel_index_list: List[int] = []
        node_rows = []
        for node in self.nodes:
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
            row["mesh_cluster_index"] = np.uint32(node["mesh_cluster_index"])
            row["voxel_index_offset"] = np.uint32(len(voxel_index_list))
            row["voxel_index_count"] = np.uint32(len(node["voxel_clusters"]))
            voxel_index_list.extend(int(c) for c in node["voxel_clusters"])
            node_rows.append(row)
        arrays.nodes = _stack(node_rows, NODE_DTYPE)
        arrays.voxel_cluster_indices = np.asarray(voxel_index_list, dtype=np.uint32)

        bounds_min, bounds_max, sphere = self._bounds()
        arrays.bounds_min = bounds_min
        arrays.bounds_max = bounds_max
        arrays.sphere = sphere
        arrays.voxel_materials_mask = self._voxel_materials_mask()
        arrays.expected = expected
        return arrays.as_dict()

    def _encode_vertex_attributes(
        self,
        position: np.ndarray,
        cluster_index: int,
        record_index: int,
        bias: np.ndarray,
        scale: np.ndarray,
        kind: str = "mesh",
    ) -> bytes:
        out = bytearray()
        normal = _unit_vector(record_index + 7 * cluster_index, 11)
        nx, ny = octahedron_encode(normal)
        out.extend([nx, ny, 0, 0])
        if self.has_tangents:
            tangent = _unit_vector(record_index + 13 * cluster_index, 23)
            tx, ty = octahedron_encode(tangent)
            sign = int(record_index % 2 == 0)
            out.extend([tx, ty, 0xFF if sign else 0x00, 0])
        if self.has_vertex_colors or kind == "voxel":
            if kind == "voxel" and not self.has_vertex_colors:
                out.extend([255, 255, 255, 255])
            else:
                out.extend(
                    [
                        int(_mix(record_index, 31) * 255.0),
                        int(_mix(record_index, 37) * 255.0),
                        int(_mix(record_index, 41) * 255.0),
                        int(128 + _mix(record_index, 43) * 127.0),
                    ]
                )
        for uv_index in range(self.num_tex_coords):
            for comp in range(2):
                value = _mix(record_index * 8 + uv_index * 2 + comp, 53 + cluster_index)
                q = quantize_uv(value, float(bias[uv_index][comp]), float(scale[uv_index][comp]))
                out.extend([q & 0xFF, (q >> 8) & 0xFF])
        return bytes(out)

    def _bounds(self) -> Tuple[np.ndarray, np.ndarray, np.ndarray]:
        points = []
        for cluster_index in range(len(self.mesh_specs)):
            points.append(self.world_positions(cluster_index))
        all_points = np.concatenate(points, axis=0).astype(np.float64)
        minimum = all_points.min(axis=0).astype(np.float32)
        maximum = all_points.max(axis=0).astype(np.float32)
        center = (all_points.mean(axis=0)).astype(np.float32)
        radius = np.float32(
            float(np.sqrt(((all_points - all_points.mean(axis=0)) ** 2).sum(axis=1)).max()) * 1.02
        )
        return minimum, maximum, np.array([center[0], center[1], center[2], radius], dtype=np.float32)

    def _voxel_materials_mask(self) -> int:
        mask = 0
        for voxels in self.voxel_specs:
            if voxels is None:
                continue
            for brick in voxels.bricks:
                mask |= 1 << brick.material
        return mask

    def write(self, path: str, compress: bool = False) -> Dict[str, object]:
        arrays = self.pack()
        counts = (
            len(arrays["material_blob"]),
            len(arrays["instances"]),
            len(arrays["nodes"]),
            len(arrays["voxel_cluster_indices"]),
            len(arrays["clusters"]),
            len(arrays["material_ranges"]),
            len(arrays["decode_infos"]),
            len(arrays["mesh_positions"]),
            len(arrays["mesh_indices"]),
            len(arrays["mesh_attributes"]),
            len(arrays["bricks"]),
            len(arrays["voxel_attributes"]),
        )
        payload_bytes = bytearray()
        for name, size in zip(ARRAY_NAMES, counts):
            if name == "material_names":
                payload_bytes.extend(arrays["material_blob"])
            else:
                payload_bytes.extend(np.asarray(arrays[name]).tobytes(order="C"))
        if len(payload_bytes) != sum(c * e for c, e in zip(counts, ELEMENT_SIZES)):
            raise RuntimeError("payload length does not match the array table")

        flags = 0
        written_payload = bytes(payload_bytes)
        if compress:
            frame = try_compress(written_payload)
            if frame is None:
                raise RuntimeError("lz4 is not importable, cannot write a compressed asset")
            written_payload = frame
            flags = FLAG_COMPRESSED

        header = bytearray(b"\x00" * HEADER_SIZE)
        header[0:4] = MAGIC
        struct.pack_into("<III", header, 4, CONTAINER_VERSION, FORMAT_VERSION, flags)
        struct.pack_into("<QQ", header, 16, len(payload_bytes), self._voxel_materials_mask())
        version = self.builder_version.encode("ascii")
        if len(version) >= 64:
            raise ValueError("builder version must be shorter than 64 ASCII characters")
        header[32 : 32 + len(version)] = version
        struct.pack_into("<I", header, 96, 64)
        struct.pack_into("<f", header, 100, 0.0)
        struct.pack_into("<IIII", header, 104, 0, self.voxel_ndf, 0, 128)
        struct.pack_into("<i", header, 120, self.normal_precision)
        struct.pack_into("<IIIII", header, 124, NORMAL_BITS, UV_BITS, self.num_tex_coords, 1 if self.has_tangents else 0, 1 if self.has_vertex_colors else 0)
        struct.pack_into("<3f", header, 144, *[float(v) for v in arrays["bounds_min"]])
        struct.pack_into("<3f", header, 156, *[float(v) for v in arrays["bounds_max"]])
        struct.pack_into("<4f", header, 168, *[float(v) for v in arrays["sphere"]])
        struct.pack_into("<I", header, 184, len(self.material_names))
        struct.pack_into("<12I", header, 188, *counts)
        if len(header) != HEADER_SIZE:
            raise RuntimeError("header is not 240 bytes")

        directory = os.path.dirname(os.path.abspath(path))
        if directory:
            os.makedirs(directory, exist_ok=True)
        with open(path, "wb") as handle:
            handle.write(bytes(header))
            handle.write(written_payload)

        manifest = {
            "path": os.path.abspath(path).replace("\\", "/"),
            "file_size": os.path.getsize(path),
            "compressed": bool(compress),
            "flags": flags,
            "payload_size": len(payload_bytes),
            "num_materials": len(self.material_names),
            "material_names": list(self.material_names),
            "num_tex_coords": self.num_tex_coords,
            "has_tangents": self.has_tangents,
            "has_vertex_colors": self.has_vertex_colors,
            "mesh_attribute_stride": self.mesh_attribute_stride(),
            "voxel_attribute_stride": self.voxel_attribute_stride(),
            "counts": dict(zip(ARRAY_NAMES, [int(c) for c in counts])),
            "arrays": arrays,
            "bounds_min": [float(v) for v in arrays["bounds_min"]],
            "bounds_max": [float(v) for v in arrays["bounds_max"]],
            "lod_sphere": [float(v) for v in arrays["sphere"]],
            "voxel_materials_mask": int(self._voxel_materials_mask()),
            "bricks": arrays["expected"]["bricks"],
            "attributes": arrays["expected"]["attributes"],
            "decode_infos": arrays["expected"]["uvs"],
            "cluster_space": list(self.cluster_space),
            "nodes": [
                {
                    "index": int(i),
                    "leaf": bool(n["child0"] == K_INVALID_INDEX),
                    "instance_index": int(n["instance_index"]),
                    "mesh_cluster_index": int(n["mesh_cluster_index"]),
                    "voxel_clusters": [int(c) for c in n["voxel_clusters"]],
                }
                for i, n in enumerate(self.nodes)
            ],
        }
        return manifest


class _EmptyArrays(object):
    def __init__(self) -> None:
        self.material_blob = b""
        self.instances = np.zeros(0, dtype=INSTANCE_DTYPE)
        self.nodes = np.zeros(0, dtype=NODE_DTYPE)
        self.voxel_cluster_indices = np.zeros(0, dtype=np.uint32)
        self.clusters = np.zeros(0, dtype=CLUSTER_DTYPE)
        self.material_ranges = np.zeros(0, dtype=MATERIAL_RANGE_DTYPE)
        self.decode_infos = np.zeros(0, dtype=DECODE_INFO_DTYPE)
        self.mesh_positions = np.zeros((0, 3), dtype=np.float32)
        self.mesh_indices = np.zeros(0, dtype=np.uint32)
        self.mesh_attributes = np.zeros(0, dtype=np.uint8)
        self.bricks = np.zeros(0, dtype=BRICK_DTYPE)
        self.voxel_attributes = np.zeros(0, dtype=np.uint8)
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
            "voxel_cluster_indices": self.voxel_cluster_indices,
            "clusters": self.clusters,
            "material_ranges": self.material_ranges,
            "decode_infos": self.decode_infos,
            "mesh_positions": self.mesh_positions,
            "mesh_indices": self.mesh_indices,
            "mesh_attributes": self.mesh_attributes,
            "bricks": self.bricks,
            "voxel_attributes": self.voxel_attributes,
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


def _decode_info_for(cluster_index: int, num_tex_coords: int) -> Tuple[np.ndarray, np.ndarray]:
    bias = np.zeros((MAX_UVS, 2), dtype=np.float32)
    scale = np.zeros((MAX_UVS, 2), dtype=np.float32)
    for uv in range(num_tex_coords):
        base = np.float32(0.02 * uv + 0.01 * (cluster_index % 5))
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


def read_back(path: str) -> Dict[str, object]:
    """Parse a container without numpy views of the contract dtypes.

    Returns the header, the array table and the payload split by byte range.
    Used to prove that the bytes on disk match the manifest the builder produced.
    """
    with open(path, "rb") as handle:
        blob = handle.read()
    if len(blob) < HEADER_SIZE:
        raise AssertionError("file %s is shorter than the 240 byte header" % path)
    header = blob[:HEADER_SIZE]
    if header[0:4] != MAGIC:
        raise AssertionError("bad magic %r" % header[0:4])
    container_version, format_version, flags = struct.unpack_from("<III", header, 4)
    payload_size, voxel_mask = struct.unpack_from("<QQ", header, 16)
    builder_version = header[32:96].split(b"\x00")[0].decode("ascii")
    num_tex_coords = struct.unpack_from("<I", header, 132)[0]
    has_tangents = struct.unpack_from("<I", header, 136)[0] != 0
    has_vertex_colors = struct.unpack_from("<I", header, 140)[0] != 0
    bounds_min = struct.unpack_from("<3f", header, 144)
    bounds_max = struct.unpack_from("<3f", header, 156)
    sphere = struct.unpack_from("<4f", header, 168)
    num_materials = struct.unpack_from("<I", header, 184)[0]
    counts = struct.unpack_from("<12I", header, 188)
    if container_version != CONTAINER_VERSION:
        raise AssertionError("container version %d" % container_version)
    if format_version != FORMAT_VERSION:
        raise AssertionError("format version %d" % format_version)
    expected_payload = sum(c * e for c, e in zip(counts, ELEMENT_SIZES))
    if expected_payload != payload_size:
        raise AssertionError("array table needs %d bytes, header says %d" % (expected_payload, payload_size))
    raw = blob[HEADER_SIZE:]
    if flags & FLAG_COMPRESSED:
        frame = _import_lz4_frame()
        if frame is None:
            raise AssertionError("lz4 is required to read a compressed container")
        raw = frame.decompress(raw)
    if len(raw) != payload_size:
        raise AssertionError("payload is %d bytes, header promises %d" % (len(raw), payload_size))
    ranges: Dict[str, Tuple[int, int]] = {}
    cursor = 0
    for name, count, size in zip(ARRAY_NAMES, counts, ELEMENT_SIZES):
        ranges[name] = (cursor, count * size)
        cursor += count * size
    return {
        "magic": header[0:4].decode("ascii"),
        "container_version": container_version,
        "format_version": format_version,
        "flags": flags,
        "payload_size": payload_size,
        "voxel_materials_mask": voxel_mask,
        "builder_version": builder_version,
        "num_rays": struct.unpack_from("<I", header, 96)[0],
        "normal_bits": struct.unpack_from("<I", header, 124)[0],
        "uv_bits": struct.unpack_from("<I", header, 128)[0],
        "num_tex_coords": num_tex_coords,
        "has_tangents": has_tangents,
        "has_vertex_colors": has_vertex_colors,
        "bounds_min": bounds_min,
        "bounds_max": bounds_max,
        "lod_sphere": sphere,
        "num_materials": num_materials,
        "material_names": unpack_material_names(raw[ranges["material_names"][0] : ranges["material_names"][0] + ranges["material_names"][1]], num_materials),
        "counts": dict(zip(ARRAY_NAMES, [int(c) for c in counts])),
        "ranges": ranges,
        "payload": raw,
        "pad": bytes(header[236:240]),
    }


def verify_written(path: str, manifest: Dict[str, object]) -> Dict[str, object]:
    """Re-read a written asset and check header, counts, brick bits, attributes."""
    info = read_back(path)
    problems: List[str] = []
    if info["flags"] != manifest["flags"]:
        problems.append("flags mismatch")
    if info["payload_size"] != manifest["payload_size"]:
        problems.append("payload_size mismatch")
    if info["counts"] != manifest["counts"]:
        problems.append("array counts mismatch: %s vs %s" % (info["counts"], manifest["counts"]))
    if info["material_names"] != manifest["material_names"]:
        problems.append("material names mismatch")
    if info["num_tex_coords"] != manifest["num_tex_coords"]:
        problems.append("num_tex_coords mismatch")
    if info["has_tangents"] != manifest["has_tangents"]:
        problems.append("has_tangents mismatch")
    if info["has_vertex_colors"] != manifest["has_vertex_colors"]:
        problems.append("has_vertex_colors mismatch")
    if info["voxel_materials_mask"] != manifest["voxel_materials_mask"]:
        problems.append("voxel_materials_mask mismatch")
    if info["pad"] != b"\x00\x00\x00\x00":
        problems.append("header tail padding is not zero")
    if info["ranges"]["voxel_attributes"][1] != info["counts"]["voxel_attributes"]:
        problems.append("voxel attribute byte count is wrong")

    payload = info["payload"]
    brick_start = info["ranges"]["bricks"][0]
    for entry in manifest["bricks"]:
        offset = brick_start + int(entry["brick_offset"]) * BRICK_DTYPE.itemsize
        words = struct.unpack_from("<5I", payload, offset)
        unpacked = unpack_brick_words(words)
        if unpacked["mask"] != int(entry["mask"]):
            problems.append("brick %d mask mismatch" % entry["brick_offset"])
        if tuple(unpacked["position"]) != tuple(int(v) for v in entry["position"]):
            problems.append("brick %d position mismatch %s" % (entry["brick_offset"], unpacked["position"]))
        if tuple(unpacked["block_max"]) != tuple(int(v) for v in entry["block_max"]):
            problems.append("brick %d blockMax mismatch" % entry["brick_offset"])
        if unpacked["vertex_offset"] != int(entry["vertex_offset"]):
            problems.append("brick %d vertex offset mismatch" % entry["brick_offset"])
        if offsets_in_mask_order(unpacked["mask"]) != [tuple(int(v) for v in o) for o in entry["offsets"]]:
            problems.append("brick %d decoded occupancy mismatch" % entry["brick_offset"])

    for entry in manifest["attributes"]:
        base = info["ranges"]["mesh_attributes" if entry["kind"] == "mesh" else "voxel_attributes"][0]
        start = base + int(entry["index"]) * int(entry["stride"])
        chunk = payload[start : start + int(entry["stride"])]
        if chunk != bytes(entry["bytes"]):
            problems.append("%s attribute bytes differ for cluster %d" % (entry["kind"], entry["cluster"]))
        # UV words must live inside bias + q * scale for the cluster decode info.
        uv_sets = int(info["num_tex_coords"])
        if uv_sets:
            decode = [d for d in manifest["decode_infos"] if d["cluster"] == entry["cluster"]]
            if decode:
                bias = decode[0]["bias"]
                scale = decode[0]["scale"]
                uv_base = int(entry["stride"]) - 4 * uv_sets
                for uv_index in range(uv_sets):
                    for comp in range(2):
                        at = uv_base + 4 * uv_index + 2 * comp
                        q = int(chunk[at]) | (int(chunk[at + 1]) << 8)
                        low = float(bias[uv_index][comp])
                        high = low + 65535.0 * float(scale[uv_index][comp])
                        value = low + q * float(scale[uv_index][comp])
                        if not (low - 1e-5 <= value <= high + 1e-5):
                            problems.append("uv out of range for cluster %d" % entry["cluster"])

    if problems:
        raise AssertionError("; ".join(problems[:6]))
    return info
