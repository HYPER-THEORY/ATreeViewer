"""Debug overlay for the viewport (owner dev2, contract 9.2 layer list).

The overlay is one line list plus one glyph list, drawn after the geometry with
depth testing off so a box stays readable when it is inside a leaf. It knows
nothing about the voxel backend: every input comes from the resolved draw records,
the item list and, when the caller attaches one, the node table of the resource.
Line geometry is therefore identical for both backends; only the status block
spells the backend name in text.

Layer list, exactly ``channels.DEBUG_LAYER_NAMES``:

``bvh_box``
    The node hierarchy boxes, one wire box per node row carrying
    ``bounds_min``/``bounds_max``. Those columns are assembly space boxes (see
    docs/FORMAT.md), so they are drawn as they are and no instance matrix is
    applied to them.
``lod_sphere``
    ``lod_sphere`` of every node row as a three ring wire sphere, so an
    over-generous LOD bound is visible as a ball around a thin branch.
``representation_bounds``
    World space AABB of each resolved draw, deduplicated per node and representation.
    This is the layer that makes a wrong instance transform obvious.
``mip_label``
    Text. One ``n<node> c<representation> m<mip_level>`` label at the centre of every
    drawn representation, white, and the accent for a representation whose node is in the
    selection handed to ``ViewerRenderer.set_debug_selection``; plus a fixed status
    block in the top left corner repeating the active channel, mip level and voxel
    backend. Glyphs come from ``render/debug_font.py``.
``selection_hull``
    Accent coloured, slightly inflated outline with a corner tick on all eight
    corners, so it is distinguishable from ``representation_bounds`` even where the two
    overlap. Drawn for the selected nodes, and for every resolved representation while no
    selection is set, which is reported in a note.
``voxel_grid_hint``
    The voxel lattice of every voxel representation: lines along each axis at
    ``voxel_size`` pitch, thinned so a large representation cannot upload a million
    vertices.

Vertex ABI (must match ``shaders/debug.wgsl``), sixteen float32 per vertex:

    slot 0  corner  vec4  xy pixel offset from the anchor, zw unit quad corner
    slot 1  anchor  vec4  xyz position, w 0 for a screen anchor and 1 for world
    slot 2  color   vec4  display space rgba
    slot 3  uv      vec4  xy atlas uv min, zw atlas uv max

Binding ABI: ``@group(0) @binding(0)`` is the shared ``FrameUniform`` the rest of
the renderer uses and whose layout is handed in so both agree exactly, and
``@group(1)`` belongs to this module: binding 0 the overlay uniform (viewport and
atlas metrics), binding 1 the font atlas texture, binding 2 the atlas sampler.
"""

from __future__ import annotations

import math
from typing import Any, Dict, List, Optional, Sequence, Tuple

import numpy as np

from . import channels as channels_module

#: Sixteen float32 per vertex, four 16 byte slots. See the module docstring.
VERTEX_FLOATS = 16
VERTEX_BYTES = VERTEX_FLOATS * 4
#: Float32 of the overlay uniform: screen, atlas and cell sizes plus one spare.
UNIFORM_FLOATS = 8
UNIFORM_BYTES = UNIFORM_FLOATS * 4
#: A label glyph is two triangles.
VERTS_PER_GLYPH = 6

#: Layer colours, display space rgba, chosen so that no two layers share a hue and
#: none of them collides with the background gradient (``#bdc3c7`` to
#: ``#2c3e50``). ``tests/test_render_debug.py`` asserts these exact values, so
#: changing one is a contract change. The only deliberate repeat is the accent:
#: ``selection_hull`` draws it and a selected node's ``mip_label`` text uses it,
#: which is what contract 9.2 asks for.
LAYER_COLORS: Dict[str, Tuple[float, float, float, float]] = {
    "bvh_box": (0.30, 0.70, 1.00, 1.0),
    "lod_sphere": (1.00, 0.84, 0.20, 1.0),
    "representation_bounds": (1.00, 0.40, 0.80, 1.0),
    "selection_hull": (
        float(channels_module.ACCENT_RGB[0]),
        float(channels_module.ACCENT_RGB[1]),
        float(channels_module.ACCENT_RGB[2]),
        1.0,
    ),
    "voxel_grid_hint": (0.95, 0.45, 0.15, 1.0),
    "mip_label": (1.00, 1.00, 1.00, 1.0),
}

#: Wire box as twelve pairs into ``box_corners``.
BOX_EDGES: Tuple[Tuple[int, int], ...] = (
    (0, 1), (2, 3), (4, 5), (6, 7),
    (0, 2), (1, 3), (4, 6), (5, 7),
    (0, 4), (1, 5), (2, 6), (3, 7),
)
#: Corner order matching ``BOX_EDGES``: x, y, z each low then high, so index bit 0
#: is x, bit 1 is y and bit 2 is z. Mirrors ``geometry.world_aabb`` meshgrid order.
CORNER_SIGNS: Tuple[Tuple[float, float, float], ...] = (
    (-1.0, -1.0, -1.0), (1.0, -1.0, -1.0),
    (-1.0, 1.0, -1.0), (1.0, 1.0, -1.0),
    (-1.0, -1.0, 1.0), (1.0, -1.0, 1.0),
    (-1.0, 1.0, 1.0), (1.0, 1.0, 1.0),
)
#: Rings of the LOD sphere wire frame, and the segments per ring.
SPHERE_RINGS: Tuple[Tuple[int, int, int], ...] = ((0, 1, 2), (1, 2, 0), (2, 0, 1))
SPHERE_SEGMENTS = 24
#: ``voxel_grid_hint`` thins the lattice so the vertex count stays bounded.
GRID_MAX_STEPS_PER_AXIS = 8
#: Upper bound on node rows the overlay walks, so a pathological asset cannot stall
#: a frame. The truncation is reported through ``stats()["notes"]``.
NODE_LIMIT = 4096


def box_corners(bounds: Sequence[float]) -> np.ndarray:
    """Eight ``(8, 3)`` corners of a ``(2, 3)`` box, in ``BOX_EDGES`` order."""
    array = np.asarray(bounds, np.float32).reshape(2, 3)
    center = (array[0] + array[1]) * 0.5
    half = (array[1] - array[0]) * 0.5
    signs = np.asarray(CORNER_SIGNS, np.float32)
    return (center + signs * half).astype(np.float32)


def _to_world(points: np.ndarray, transform: Optional[np.ndarray]) -> np.ndarray:
    if transform is None:
        return points
    matrix = np.asarray(transform, np.float32).reshape(4, 4)
    return (points @ matrix[:3, :3].T + matrix[:3, 3]).astype(np.float32)


def _push_line(
    out: List[float], p0: Sequence[float], p1: Sequence[float],
    color: Sequence[float],
) -> None:
    """Append two world anchored line vertices."""
    for point in (p0, p1):
        out.extend(
            (
                0.0, 0.0, 0.0, 0.0,  # corner
                float(point[0]), float(point[1]), float(point[2]), 1.0,  # anchor
                float(color[0]), float(color[1]), float(color[2]), float(color[3]),
                0.0, 0.0, 0.0, 0.0,  # uv
            )
        )


def box_lines(
    out: List[float], bounds: Sequence[float], color: Sequence[float],
    transform: Optional[np.ndarray] = None, scale: float = 1.0,
) -> int:
    """Append the twelve edges of one box. Returns the vertices added."""
    corners = box_corners(bounds)
    if scale != 1.0:
        center = corners.mean(axis=0)
        corners = center + (corners - center) * np.float32(scale)
    corners = _to_world(corners, transform)
    before = len(out)
    for a, b in BOX_EDGES:
        _push_line(out, corners[a], corners[b], color)
    return (len(out) - before) // VERTEX_FLOATS


def corner_ticks(
    out: List[float], bounds: Sequence[float], color: Sequence[float],
    fraction: float = 0.18, transform: Optional[np.ndarray] = None,
) -> int:
    """Append short spikes at each corner: the selection hull's second cue."""
    corners = box_corners(bounds)
    center = corners.mean(axis=0)
    before = len(out)
    for corner in corners:
        direction = corner - center
        norm = float(np.linalg.norm(direction))
        if norm <= 1.0e-6:
            continue
        size = float(np.max(corners.max(axis=0) - corners.min(axis=0))) or 1.0
        tip = corner + (direction / np.float32(norm)) * np.float32(size * fraction)
        _push_line(out, _to_world(corner.reshape(1, 3), transform)[0],
                   _to_world(tip.reshape(1, 3), transform)[0], color)
    return (len(out) - before) // VERTEX_FLOATS


def sphere_lines(
    out: List[float], sphere: Sequence[float], color: Sequence[float],
    transform: Optional[np.ndarray] = None, segments: int = SPHERE_SEGMENTS,
) -> int:
    """Append a three ring wire sphere from an ``(4,)`` ``xyz + radius`` record."""
    array = np.asarray(sphere, np.float32).reshape(-1)
    if array.size < 4 or not np.all(np.isfinite(array)):
        return 0
    center = array[:3]
    radius = float(array[3])
    if radius <= 0.0:
        return 0
    steps = max(6, int(segments))
    angles = np.arange(steps, dtype=np.float32) * np.float32(2.0 * math.pi / steps)
    cos = np.cos(angles) * np.float32(radius)
    sin = np.sin(angles) * np.float32(radius)
    before = len(out)
    for a, b, _fixed in SPHERE_RINGS:
        points = np.repeat(center.reshape(1, 3), steps, axis=0).astype(np.float32)
        points[:, a] += cos
        points[:, b] += sin
        points = _to_world(points, transform)
        for index in range(steps):
            _push_line(out, points[index], points[(index + 1) % steps], color)
    return (len(out) - before) // VERTEX_FLOATS


def grid_lines(
    out: List[float], bounds: Sequence[float], pitch: float,
    color: Sequence[float], transform: Optional[np.ndarray] = None,
    max_steps: int = GRID_MAX_STEPS_PER_AXIS,
    thinned: Optional[List[Tuple[str, int, int]]] = None,
    ragged: Optional[List[Tuple[str, float]]] = None,
) -> int:
    """Append the voxel lattice of one representation box at ``pitch`` spacing.

    Each of the three line directions draws segments parallel to itself, stepped along one
    perpendicular axis at grid pitch and placed on both extremes of the other perpendicular
    axis. The stepped axis cycles with the direction -- ``y`` for the ``x`` direction, ``z``
    for ``y``, ``x`` for ``z`` -- so every axis carries the stepped lattice of exactly one
    direction and no axis is only ever an extreme. Taking the perpendicular pair in stored
    order instead stepped ``x`` twice and never stepped ``z`` at all, so a reader comparing
    the hint against the representation's voxel count was counting two lattices in one axis and
    none in the other.

    ``bounds`` is the AABB of the voxel *centers* (``core.resource`` builds it with
    ``positions_bounds`` over the centers it expands later by half an edge), so the faces
    of the outermost cubes sit half a pitch outside it. Walking the box as given anchored
    the first line on the center plane and drew a lattice inset from the voxels a viewer is
    looking at; growing it by half a pitch per side puts each line on a cube face and makes
    ``steps`` the voxel count, which is what the hint is supposed to count.

    Planes are laid out from the low face at whole pitches and the count is what
    ``floor``s into the box, so the last plane of a box that is a whole number of pitches
    wide lands exactly on its far face and a box that is not leaves its remainder outside.
    Rounding the count instead put a plane up to half a pitch past the box the hint is
    supposed to describe, and clamping that plane back onto the far face -- which an older
    version of this function did -- keeps the overshoot honest about the box while lying
    about the pitch, so neither is what is done here. Ask for the remainder instead: a
    nonzero ``ragged`` entry means this representation's reported pitch does not tile the box its
    centers describe, which is a fact about the asset rather than about the hint.

    ``max_steps`` keeps the count per axis under a limit so a fine representation still shows its
    outline instead of a solid block: the hint says "voxels live here", not every voxel.
    ``thinned`` collects one ``(axis, planes kept, planes total)`` per decimated axis so the
    caller can say so: a thinned grid shows some planes and not others, and a reader counting
    the lines against the representation's voxel count has to be able to tell thinning from an
    absent plane. ``ragged`` collects one ``(axis, leftover pitches)`` per axis whose far
    face is not a cube face for the same reason. A leftover is only reported when it is
    larger than what float32 storage of ``bounds`` can distinguish, since the box arrives as
    world coordinates and the pitch as a separate number.
    """
    array = np.asarray(bounds, np.float32).reshape(2, 3)
    half = 0.5 * float(pitch)
    lo = array[0].astype(np.float32) - np.float32(half)
    hi = array[1].astype(np.float32) + np.float32(half)
    span = hi - lo
    if not np.all(np.isfinite(array)) or float(pitch) <= 0.0:
        return 0
    before = len(out)
    local: List[Tuple[str, int, int]] = []
    rough: List[Tuple[str, float]] = []
    budget = max(2, int(max_steps) + 1)
    step = float(pitch)
    # Nothing this box says about a fraction of a pitch is trustworthy below about an
    # ulp of its own coordinates divided by the pitch, so a remainder that small is
    # storage error rather than a fact about the asset. Capped because a pitch far
    # smaller than the box offset cannot resolve its own lattice at all, and this
    # function then declines to claim it is ragged.
    noise = min(0.25, 8.0 * float(np.finfo(np.float32).eps)
                * max(1.0, float(np.max(np.abs(array)))) / step)
    for direction in range(3):
        # The axis the lattice is stepped along rotates with the line direction instead of
        # following list order, so the three directions step the three different axes.
        near_axis = (direction + 1) % 3
        far_axis = (direction + 2) % 3
        extent = float(span[near_axis])
        if extent <= 0.0:
            continue
        # Whole pitches that fit between the two faces, plus the face they end on. The
        # tolerance is float32 noise on a box that was built by multiplying an integer cell
        # count by a pitch, which has to count as a whole number of cells.
        ratio = extent / step
        cells = int(math.floor(ratio + noise))
        planes = max(1, cells + 1)
        leftover = ratio - float(cells)
        if leftover > noise:
            rough.append(("xyz"[near_axis], leftover))
        # Evenly spread indices that keep both end planes of the lattice. A fixed stride
        # dropped the far plane whenever the count was not a multiple of it, so the grid
        # quietly stopped short of the representation instead of showing the whole lattice thinned.
        count = min(planes, budget)
        if count >= planes:
            picks = range(planes)
        else:
            picks = [int(round(idx * (planes - 1) / float(count - 1)))
                     for idx in range(count)]
            local.append(("xyz"[near_axis], count, planes))
        for index in picks:
            position = float(lo[near_axis]) + index * step
            for extreme in (float(lo[far_axis]), float(hi[far_axis])):
                p0 = lo.copy()
                p1 = lo.copy()
                p0[direction] = float(lo[direction])
                p1[direction] = float(hi[direction])
                p0[near_axis] = np.float32(position)
                p1[near_axis] = np.float32(position)
                p0[far_axis] = np.float32(extreme)
                p1[far_axis] = np.float32(extreme)
                _push_line(
                    out,
                    _to_world(p0.reshape(1, 3), transform)[0],
                    _to_world(p1.reshape(1, 3), transform)[0],
                    color,
                )
    if thinned is not None:
        thinned.extend(local)
    if ragged is not None:
        ragged.extend(rough)
    return (len(out) - before) // VERTEX_FLOATS


def nodes_of(source: Any) -> Optional[np.ndarray]:
    """Structured node table of a resource, or ``None`` when unreachable.

    Accepts what the callers actually hand over: a ``core.resource.Resource``
    (``.nodes``), a plain structured numpy array, or a mapping with a ``nodes``
    key. An unstructured array is rejected rather than guessed at, because reading
    a byte blob as node rows would draw nonsense and look like a working layer.
    """
    if isinstance(source, dict):
        candidate = source.get("nodes")
    elif source is None:
        return None
    else:
        candidate = getattr(source, "nodes", source)
    if isinstance(candidate, np.ndarray) and candidate.dtype.names:
        return candidate
    return None


def _column(nodes: np.ndarray, name: str, width: int) -> Optional[np.ndarray]:
    if name not in (nodes.dtype.names or ()):
        return None
    try:
        values = np.asarray(nodes[name], np.float32)
    except (TypeError, ValueError):
        return None
    if values.ndim == 1:
        if width != 1 and values.size != nodes.shape[0] * width:
            return None
        values = values.reshape(nodes.shape[0], width) if values.size else values.reshape(0, width)
    if values.ndim != 2 or values.shape[1] < width:
        return None
    return values[:, :width]


def hierarchy_lines(
    source: Any, layers: Dict[str, bool],
    colors: Optional[Dict[str, Sequence[float]]] = None,
    limit: int = NODE_LIMIT,
) -> Tuple[List[float], int, List[str]]:
    """Line vertices contributed by the node table of ``source``.

    Returns ``(vertices, rows_used, notes)``. A column the table does not carry is
    reported in ``notes`` instead of silently emptying the layer: an overlay that
    draws nothing and says nothing is indistinguishable from a broken toggle.

    The node rows are drawn in the space the table stores them in, which for
    ``AtreeResource`` is assembly space: docs/FORMAT.md fixes ``bounds_min``,
    ``bounds_max`` and ``lod_sphere`` as "subtree box, assembly space", and the
    same section warns that applying the instance matrix to assembly space data
    double transforms it. The instance matrix is therefore not consulted here; the
    per item model matrix reaches the overlay through the draw records, which is
    what ``representation_bounds`` and the hull of a selected representation read.
    """
    palette = dict(LAYER_COLORS)
    if colors:
        palette.update(colors)
    out: List[float] = []
    notes: List[str] = []
    nodes = nodes_of(source)
    if nodes is None:
        wanted = [
            name for name in ("bvh_box", "lod_sphere", "mip_label") if layers.get(name)
        ]
        if wanted:
            notes.append(
                "no node table for %s: call set_debug_source" % "/".join(wanted)
            )
        return out, 0, notes
    rows = int(nodes.shape[0])
    count = min(rows, int(limit))
    mins = _column(nodes, "bounds_min", 3)
    maxs = _column(nodes, "bounds_max", 3)
    spheres = _column(nodes, "lod_sphere", 4)
    mips = _column(nodes, "mip_level", 1)
    if layers.get("bvh_box"):
        if mins is None or maxs is None:
            notes.append("bvh_box: the node table has no bounds_min/bounds_max")
        else:
            for index in range(count):
                box = np.stack([mins[index], maxs[index]])
                box_lines(out, box, palette["bvh_box"])
    if layers.get("lod_sphere"):
        if spheres is None:
            notes.append("lod_sphere: the node table has no lod_sphere column")
        else:
            for index in range(count):
                sphere_lines(out, spheres[index], palette["lod_sphere"])
    if layers.get("mip_label") and mips is None:
        notes.append("mip_label: the node table has no mip_level column")
    if rows > count:
        notes.append("node table truncated at %d of %d rows" % (count, rows))
    return out, count, notes


def node_mip_levels(source: Any) -> Optional[np.ndarray]:
    """``mip_level`` of every node row as a flat int array, or ``None``.

    ``mip_label`` reads this through the node table rather than through the draw
    records, because the mip level is a property of the BVH node and several
    representations can share it.
    """
    nodes = nodes_of(source)
    if nodes is None:
        return None
    column = _column(nodes, "mip_level", 1)
    if column is None:
        return None
    return np.asarray(column.reshape(-1), np.int64)


def label_vertices(
    text: str, origin: Sequence[float], cell: Sequence[float],
    color: Sequence[float], atlas_size: Sequence[float],
    anchor: Optional[Sequence[float]] = None,
    line_height: Optional[float] = None,
) -> List[float]:
    """Append the glyph quads of one label, six vertices per glyph.

    ``origin`` is the top left of the text box in pixels when ``anchor`` is None,
    otherwise it is an offset in pixels from a world ``anchor`` position. The
    shader does the projection, so a world anchored label follows the model while
    the camera moves and nothing here is rebuilt per frame.
    """
    from . import debug_font

    out: List[float] = []
    cell_w = float(cell[0])
    cell_h = float(cell[1]) if len(cell) > 1 else cell_w
    step = float(line_height if line_height is not None else cell_h)
    world = anchor is not None
    ax, ay, az = (
        (float(anchor[0]), float(anchor[1]), float(anchor[2]))
        if world
        else (0.0, 0.0, 0.0)
    )
    atlas_w = float(atlas_size[0]) or 1.0
    atlas_h = float(atlas_size[1]) or 1.0
    for glyph, dx, dy in debug_font.layout(text, cell_w, step):
        u0 = glyph * cell_w
        uv = (
            u0 / atlas_w, 0.0,
            (u0 + cell_w) / atlas_w, cell_h / atlas_h,
        )
        base = (
            float(origin[0]) + dx, float(origin[1]) + dy, 0.0, 0.0,
            ax, ay, az, 1.0 if world else 0.0,
            float(color[0]), float(color[1]), float(color[2]), float(color[3]),
            uv[0], uv[1], uv[2], uv[3],
        )
        for corner in ((0.0, 0.0), (1.0, 0.0), (1.0, 1.0),
                       (0.0, 0.0), (1.0, 1.0), (0.0, 1.0)):
            row = list(base)
            row[0] = base[0] + corner[0] * cell_w
            row[1] = base[1] + corner[1] * cell_h
            row[2] = corner[0]
            row[3] = corner[1]
            out.extend(row)
    return out


def status_text(
    channel: str, mip: int, backend: str, layers: Dict[str, bool],
    extra: Optional[Sequence[str]] = None,
) -> str:
    """The fixed corner block: two lines, capped and always printable ASCII."""
    head = "ch %s mip %d vox %s" % (channel, int(mip), backend)
    on = [name for name in channels_module.DEBUG_LAYER_NAMES if layers.get(name)]
    lines = [head, "debug " + (",".join(on) if on else "none")]
    if extra:
        lines.extend([str(item) for item in extra][:2])
    text = "\n".join(lines)
    return "".join(ch for ch in text if 32 <= ord(ch) <= 126 or ch == "\n")[:255]


def _worst_thinning(entries: Sequence[Tuple[str, int, int]]) -> Tuple[str, int, int]:
    """The ``(axis, kept, total)`` triple that kept the smallest share of its planes.

    Comparing the tuples instead -- which is what this did -- answers "largest kept count,
    then largest total", and that only coincides with the worst axis while every thinned
    axis keeps the same number of planes.  ``grid_lines`` currently does keep a uniform
    count, so the two agree today; the share is the claim the sentence makes, so it is the
    thing computed.
    """
    return min(entries, key=lambda entry: (
        (float(entry[1]) / float(entry[2])) if entry[2] > 0 else 1.0, -entry[2]))


def build_scene(
    layers: Dict[str, bool],
    draws: Sequence[Any],
    source: Any = None,
    channel: str = "",
    mip: int = 0,
    backend: str = "",
    atlas_size: Sequence[float] = (256.0, 16.0),
    cell: Sequence[float] = (8.0, 16.0),
    world_aabb: Optional[Any] = None,
    selection: Optional[Sequence[int]] = None,
) -> Tuple[List[float], List[float], List[str]]:
    """Assemble the whole overlay content from renderer state.

    A pure CPU function so the layer geometry is assertable without a device.
    ``world_aabb`` is injected to avoid an import cycle with ``renderer``; it maps
    ``(bounds, model)`` to a ``(2, 3)`` world box or ``None``. ``selection`` is the
    node id list the UI holds: ``selection_hull`` hulls those nodes and
    ``mip_label`` draws their text in the accent. An empty selection makes
    ``selection_hull`` fall back to every resolved representation and say so in a note, so
    the layer is never silently blank.  An empty *draw list* -- the state contract
    10.20 calls an ordinary frame -- is named by every draw driven layer too, so a
    toggle that produced nothing can be told apart from a toggle that is broken
    (contract 10.3). Returns ``(line_vertices, label_vertices,
    notes)``.
    """
    if world_aabb is None:
        from .renderer import world_aabb as world_aabb  # type: ignore

    wanted = set()
    for value in selection or ():
        try:
            wanted.add(int(value))
        except (TypeError, ValueError):
            continue
    accent = (
        float(channels_module.ACCENT_RGB[0]),
        float(channels_module.ACCENT_RGB[1]),
        float(channels_module.ACCENT_RGB[2]),
        1.0,
    )
    palette = dict(LAYER_COLORS)
    lines: List[float] = []
    labels: List[float] = []
    notes: List[str] = []
    boxes: Dict[Tuple[int, int], Optional[np.ndarray]] = {}

    def box_of(draw: Any) -> Optional[np.ndarray]:
        key = (int(draw.node), int(draw.representation_index))
        if key not in boxes:
            boxes[key] = world_aabb(draw.bounds, draw.model)
        return boxes[key]

    if layers.get("representation_bounds"):
        missing = 0
        drawn = set()
        for draw in draws:
            key = (int(draw.node), int(draw.representation_index))
            if key in drawn:
                continue
            drawn.add(key)
            box = box_of(draw)
            if box is None:
                missing += 1
                continue
            box_lines(lines, box, palette["representation_bounds"])
        if missing:
            notes.append("representation_bounds: %d draws have no usable box" % missing)
        # An empty draw list is the session contract 10.20 describes, not a rendering
        # error, but the person who just pressed the toggle still has to learn which
        # of the two happened.  A layer that draws nothing and says nothing is
        # indistinguishable from a broken toggle, which is what contract 10.3 forbids.
        if not draws:
            notes.append("representation_bounds: no resolved draw to bound")
    if layers.get("selection_hull"):
        hulls = 0
        missed = 0
        hulled = set()
        for draw in draws:
            if wanted and int(draw.node) not in wanted:
                continue
            key = (int(draw.node), int(draw.representation_index))
            if key in hulled:
                continue
            hulled.add(key)
            box = box_of(draw)
            if box is None:
                missed += 1
                continue
            box_lines(lines, box, palette["selection_hull"], scale=1.04)
            corner_ticks(lines, box, palette["selection_hull"])
            hulls += 1
        # A selected node that owns no resolved representation still has a box in the node
        # table, and the point of the hull is to see what the pick refers to.
        nodes = nodes_of(source)
        mins = _column(nodes, "bounds_min", 3) if nodes is not None else None
        maxs = _column(nodes, "bounds_max", 3) if nodes is not None else None
        if wanted and mins is not None and maxs is not None:
            rows = int(mins.shape[0])
            for index in sorted(wanted):
                if index < 0 or index >= rows:
                    notes.append("selection_hull: node %d is not in the table" % index)
                    continue
                box = np.stack([mins[index], maxs[index]])
                # Assembly space rows, no instance matrix, see hierarchy_lines.
                box_lines(lines, box, palette["selection_hull"], scale=1.04)
                corner_ticks(lines, box, palette["selection_hull"])
                hulls += 1
        if not wanted:
            if hulls:
                notes.append("selection_hull: no selection, hulling every representation_index")
            elif not draws:
                # That note is a statement about what was drawn, so it may only be
                # written when something was.  Claiming "hulling every representation" from an
                # empty scene would be worse than silence: a report reads a note as
                # evidence the layer ran.  Draws that exist but have no usable box are
                # already accounted for by the missed count below.
                notes.append("selection_hull: no resolved draw to hull")
        elif not hulls:
            notes.append(
                "selection_hull: none of %s matches a representation or node"
                % ",".join(str(i) for i in sorted(wanted))
            )
        if missed:
            notes.append("selection_hull: %d draws have no usable box" % missed)
    if layers.get("voxel_grid_hint"):
        missing_box = 0
        thinned: List[Tuple[str, int, int]] = []
        ragged: List[Tuple[str, float]] = []
        for draw in draws:
            if not bool(draw.voxel):
                continue
            box = box_of(draw)
            if box is None:
                # Same reporting rule as the other draw driven layers: a voxel
                # representation the resolver gave no box for is a real gap, not a
                # representation with no voxels.
                missing_box += 1
                continue
            pitch = float(getattr(draw, "voxel_size", 0.0) or 0.0)
            if pitch <= 0.0:
                notes.append(
                    "voxel_grid_hint: representation %d reports no voxel pitch"
                    % int(draw.representation_index)
                )
                continue
            # The lattice lives in the representation's own space: ``voxel_size`` is a local
            # pitch and the box the frustum test uses is the world hull of the rotated
            # corners, which is a wider box on a rotated instance. grid_lines takes its
            # points through the transform itself, so it wants the local bounds; handing it
            # the world hull too multiplied the instance matrix and left the grid where the
            # representation had been before it was placed.
            grid_lines(lines, draw.bounds, pitch, palette["voxel_grid_hint"], draw.model,
                       thinned=thinned, ragged=ragged)
        if missing_box:
            notes.append(
                "voxel_grid_hint: %d draws have no usable box" % missing_box
            )
        if thinned:
            # One line for the whole layer rather than three per representation: the cap is a
            # property of this hint, and the picture is still the lattice -- thinned.
            # "Worst" is the axis that kept the smallest share of its planes, which is what
            # lets a reader see that the orange planes are not all of them without drowning
            # the note list.
            _axis, kept, total = _worst_thinning(thinned)
            notes.append(
                "voxel_grid_hint: %d axes drawn thinner than the lattice, worst %d of %d "
                "planes (cap %d per axis)"
                % (len(thinned), kept, total, int(GRID_MAX_STEPS_PER_AXIS) + 1)
            )
        if ragged:
            # Planes are laid out from the low face at whole pitches, so the remainder is
            # drawn as empty box rather than as a line the reader would count as a plane.
            # For a representation the size its own pitch implies the remainder is zero, and a
            # nonzero one says the draw's pitch does not tile the box its centers describe.
            axis, worst = max(ragged, key=lambda item: item[1])
            notes.append(
                "voxel_grid_hint: %d axes whose pitch does not tile the box, remainder up to "
                "%.3f of a pitch on axis %s" % (len(ragged), worst, axis)
            )
        # A mesh-only asset legitimately has no lattice, which the loop above stays
        # quiet about on purpose; having no draws at all is a different state and is
        # the one the empty viewport actually reaches.
        if not draws:
            notes.append("voxel_grid_hint: no resolved draw to grid")
    node_lines, _rows, node_notes = hierarchy_lines(source, layers, palette)
    lines.extend(node_lines)
    notes.extend(node_notes)
    if layers.get("mip_label"):
        # The corner block is screen anchored (anchor.w = 0), so it stays put while
        # the camera moves and needs no rebuild per frame.
        labels.extend(
            label_vertices(
                status_text(channel, mip, backend, layers),
                (12.0, 10.0), cell, palette["mip_label"], atlas_size
            )
        )
        mips = node_mip_levels(source)
        anchored = 0
        labelled = set()
        for draw in draws:
            key = (int(draw.node), int(draw.representation_index))
            if key in labelled:
                # Two material ranges of one representation share one box, so one label.
                continue
            labelled.add(key)
            box = box_of(draw)
            if box is None:
                continue
            center = ((box[0] + box[1]) * 0.5).astype(np.float32)
            node = int(draw.node)
            if mips is not None and 0 <= node < int(mips.shape[0]):
                tag = "n%d c%d m%d" % (node, int(draw.representation_index), int(mips[node]))
            else:
                tag = "n%d c%d m?" % (node, int(draw.representation_index))
            labels.extend(
                label_vertices(
                    tag, (-14.0, -8.0), cell,
                    accent if node in wanted else palette["mip_label"],
                    atlas_size, anchor=center,
                )
            )
            anchored += 1
        if draws and not anchored:
            notes.append("mip_label: no draw produced a usable anchor")
    return lines, labels, notes


def idle_stats(layers: Dict[str, bool]) -> Dict[str, Any]:
    """The ``stats()`` shape of an overlay that was never created.

    ``renderer.stats()`` has to carry the ``overlay`` key whether or not a layer has
    been switched on, and one function holding the shape means the renderer cannot
    drift from ``DebugOverlay.stats`` field by field.
    """
    return {
        "layers": {
            name: bool(layers.get(name))
            for name in channels_module.DEBUG_LAYER_NAMES
        },
        "enabled": any(
            bool(layers.get(name)) for name in channels_module.DEBUG_LAYER_NAMES
        ),
        "lines": 0,
        "line_vertices": 0,
        "glyphs": 0,
        "bytes": 0,
        "rebuilt": 0,
        "draws": 0,
        "atlas": {},
        "notes": [],
        "errors": [],
    }


class DebugOverlay:
    """Owns the overlay vertex buffer, the two pipelines and the font atlas."""
    def __init__(
        self,
        device: Any,
        queue: Any,
        sample_format: str,
        depth_format: str,
        frame_layout: Any,
        sample_count: int = 1,
    ) -> None:
        self._device = device
        self._queue = queue
        self._sample_format = str(sample_format)
        self._depth_format = str(depth_format)
        self._frame_layout = frame_layout
        #: Sample count of the render pass the overlay is recorded into. wgpu validates
        #: a pipeline's ``multisample.count`` against its pass, so this is the overlay's
        #: side of that pairing rather than a quality knob. The renderer pins it to 1:
        #: glyph edges survive a 4x resolve only as averaged grey, and an overlay has to
        #: stay readable. Callers that ever draw it into a multisampled pass pass 4.
        self._sample_count = max(1, int(sample_count))
        self._layers: Dict[str, bool] = {
            name: False for name in channels_module.DEBUG_LAYER_NAMES
        }
        self._lines: List[float] = []
        self._labels: List[float] = []
        self._line_count = 0
        self._label_count = 0
        self._buffer: Any = None
        self._capacity = 0
        self._uniform: Any = None
        self._uniform_size: Tuple[float, float] = (0.0, 0.0)
        self._atlas: Any = None
        self._atlas_view: Any = None
        self._atlas_sampler: Any = None
        self._atlas_info: Dict[str, Any] = {}
        self._layout: Any = None
        self._group: Any = None
        self._pipelines: Dict[str, Any] = {}
        self._notes: List[str] = []
        self._rebuilt = 0
        self._draws = 0
        self._errors: List[str] = []
        self._disposed = False

    # -- layer flags --------------------------------------------------------

    def set_layers(self, layers: Dict[str, bool]) -> None:
        for name in channels_module.DEBUG_LAYER_NAMES:
            self._layers[name] = bool(layers.get(name))

    @property
    def layers(self) -> Dict[str, bool]:
        return {name: bool(self._layers.get(name)) for name in
                channels_module.DEBUG_LAYER_NAMES}

    @property
    def enabled(self) -> bool:
        return any(self._layers.values())

    @property
    def notes(self) -> List[str]:
        return list(self._notes)

    @property
    def errors(self) -> List[str]:
        return list(self._errors)

    def set_notes(self, notes: Sequence[str]) -> None:
        self._notes = [str(note) for note in notes if str(note).isascii()][:16]

    # -- resources ----------------------------------------------------------

    def _ensure_atlas(self) -> Dict[str, Any]:
        if self._atlas is not None:
            return self._atlas_info
        from . import debug_font

        width, height, _cell_w, data, info = debug_font.load_or_build(None)
        self._atlas_info = dict(info)
        texture = self._device.create_texture(
            label="atree-debug-atlas",
            size=(width, height, 1),
            # Stays 1 whatever ``self._sample_count`` is: this is a sampled source, not
            # an attachment. A multisampled atlas would need a multisampled view and a
            # ``textureSampleCompare``-style binding, and nothing here resolves into it.
            sample_count=1,
            dimension="2d",
            mip_level_count=1,
            format="r8unorm",
            usage=int(wgpu_texture_usage("TEXTURE_BINDING", "COPY_DST")),
        )
        array = np.frombuffer(data, np.uint8).reshape(height, width)
        # Same call shape materials_gpu._upload_mip uses: raw bytes plus a plain
        # TexelCopyBufferLayout. write_texture needs no 256 byte row alignment, so
        # the atlas can keep its natural row stride.
        self._queue.write_texture(
            {"texture": texture, "mip_level": 0, "origin": (0, 0, 0)},
            array.tobytes(),
            {"bytes_per_row": width, "rows_per_image": height},
            (width, height, 1),
        )
        self._atlas = texture
        self._atlas_view = texture.create_view()
        self._atlas_sampler = self._device.create_sampler(
            label="atree-debug-atlas-sampler",
            mag_filter="nearest",
            min_filter="nearest",
            address_mode_u="clamp-to-edge",
            address_mode_v="clamp-to-edge",
        )
        return self._atlas_info

    def atlas_metrics(self) -> Tuple[float, float, float, float]:
        """``(atlas_width, atlas_height, cell_width, cell_height)`` of the atlas.

        ``build_scene`` needs the cell grid to lay out glyph quads, and that grid
        only exists once Pillow has been asked for it, so the renderer calls this
        before assembling the label vertices. Creates the atlas texture.
        """
        info = self._ensure_atlas()
        return (
            float(info.get("width", 1)),
            float(info.get("height", 1)),
            float(info.get("cell_width", 1)),
            float(info.get("cell_height", 1)),
        )

    def _ensure_uniform(self) -> Any:
        if self._uniform is None:
            self._uniform = self._device.create_buffer(
                label="atree-debug-uniform",
                size=UNIFORM_BYTES,
                usage=wgpu_buffer_usage("UNIFORM", "COPY_DST"),
            )
        return self._uniform

    def _write_uniform(self, width: int, height: int) -> None:
        info = self._atlas_info
        packed = np.array(
            [
                float(width), float(height),
                float(info.get("width", 1)), float(info.get("height", 1)),
                float(info.get("cell_width", 1)), float(info.get("cell_height", 1)),
                0.0, 0.0,
            ],
            np.float32,
        )
        self._queue.write_buffer(self._ensure_uniform(), 0, packed.tobytes())
        self._uniform_size = (float(width), float(height))

    def _ensure_layout(self) -> Any:
        if self._layout is not None:
            return self._layout
        vertex = int(wgpu_stage("VERTEX"))
        fragment = int(wgpu_stage("FRAGMENT"))
        self._layout = self._device.create_bind_group_layout(
            label="atree-debug-overlay-layout",
            entries=[
                {
                    "binding": 0,
                    "visibility": vertex | fragment,
                    "buffer": {
                        "type": wgpu_buffer_binding_type("UNIFORM"),
                        "has_dynamic_offset": False,
                        "min_binding_size": UNIFORM_BYTES,
                    },
                },
                {
                    "binding": 1,
                    "visibility": fragment,
                    "texture": {
                        "sample_type": wgpu_texture_sample_type("FLOAT"),
                        "view_dimension": wgpu_view_dimension("D2"),
                    },
                },
                {
                    "binding": 2,
                    "visibility": fragment,
                    # A filtering sampler layout accepts type and comparison only;
                    # the nearest filters live on the sampler object itself.
                    "sampler": {"type": wgpu_sampler_binding_type("FILTERING")},
                },
            ],
        )
        return self._layout

    def _ensure_group(self) -> Any:
        if self._group is not None:
            return self._group
        self._ensure_layout()
        self._ensure_atlas()
        self._group = self._device.create_bind_group(
            label="atree-debug-overlay-group",
            layout=self._layout,
            entries=[
                {"binding": 0, "resource": {"buffer": self._ensure_uniform()}},
                {"binding": 1, "resource": self._atlas_view},
                {"binding": 2, "resource": self._atlas_sampler},
            ],
        )
        return self._group

    def _module(self) -> Any:
        from . import renderer as renderer_module

        cached = self._pipelines.get("module")
        if cached is not None:
            return cached
        module = self._device.create_shader_module(
            label="atree-debug", code=renderer_module.read_shader("debug")
        )
        self._pipelines["module"] = module
        return module

    def _pipeline(self, kind: str) -> Any:
        key = "pipeline-%s-%s-%d" % (kind, self._sample_format, self._sample_count)
        cached = self._pipelines.get(key)
        if cached is not None:
            return cached
        import wgpu

        module = self._module()
        layout = self._device.create_pipeline_layout(
            label="atree-debug-layout-%s" % kind,
            bind_group_layouts=[self._frame_layout, self._ensure_layout()],
        )
        attributes = [
            {"format": "float32x4", "offset": slot * 16, "shader_location": slot}
            for slot in range(4)
        ]
        is_lines = kind == "lines"
        # Blend lives on the color target, not on the pipeline: wgpu-py passes an
        # unknown create_render_pipeline keyword straight to the struct check.
        blend = {
            "color": {
                "src_factor": str(wgpu.BlendFactor.src_alpha),
                "dst_factor": str(wgpu.BlendFactor.one_minus_src_alpha),
                "operation": str(wgpu.BlendOperation.add),
            },
            "alpha": {
                "src_factor": str(wgpu.BlendFactor.one),
                "dst_factor": str(wgpu.BlendFactor.one_minus_src_alpha),
                "operation": str(wgpu.BlendOperation.add),
            },
        }
        pipeline = self._device.create_render_pipeline(
            # Appended, not merged into the prefix: the pass-role tests find this pipeline
            # by the ``atree-debug-pipeline`` prefix, and the overlay is pinned to one
            # sample precisely because glyphs must not be blurred by a resolve. A wgpu
            # pipeline reports nothing but its label, so the suffix is the only way to see
            # the granted count from the outside.
            label="atree-debug-pipeline-%s-x%d" % (kind, self._sample_count),
            layout=layout,
            vertex={
                "module": module,
                "entry_point": "vs_lines" if is_lines else "vs_labels",
                "buffers": [
                    {
                        "array_stride": VERTEX_BYTES,
                        "step_mode": "vertex",
                        "attributes": attributes,
                    }
                ],
            },
            fragment={
                "module": module,
                "entry_point": "fs_lines" if is_lines else "fs_labels",
                "targets": [
                    {"format": self._sample_format, "blend": blend}
                ],
            },
            primitive={
                "topology": (
                    str(wgpu.PrimitiveTopology.line_list)
                    if is_lines
                    else str(wgpu.PrimitiveTopology.triangle_list)
                ),
                "front_face": str(wgpu.FrontFace.ccw),
                "cull_mode": str(wgpu.CullMode.none),
            },
            depth_stencil={
                "format": self._depth_format,
                # An overlay has to stay readable through geometry, so it neither
                # tests nor writes depth.
                "depth_write_enabled": False,
                "depth_compare": str(wgpu.CompareFunction.always),
            },
            multisample={
                "count": self._sample_count,
                "mask": 0xFFFFFFFF,
                "alpha_to_coverage_enabled": False,
            },
        )
        self._pipelines[key] = pipeline
        return pipeline

    # -- content -----------------------------------------------------------

    def set_content(
        self, lines: Sequence[float], labels: Sequence[float],
        notes: Optional[Sequence[str]] = None,
    ) -> None:
        """Upload the line and glyph vertices. Called when the scene changed."""
        if self._disposed:
            raise RuntimeError("DebugOverlay was disposed")
        self._lines = list(lines)
        self._labels = list(labels)
        self._line_count = len(self._lines) // VERTEX_FLOATS
        self._label_count = len(self._labels) // VERTEX_FLOATS
        payload = np.asarray(self._lines + self._labels, np.float32)
        needed = int(payload.size * 4) or VERTEX_BYTES
        if self._buffer is None or needed > self._capacity:
            # Retiring the old buffer means dropping the reference, never calling
            # ``destroy()``: this runs from ``_refresh_overlay`` inside a frame, so the
            # previous frame's submit can still name it, and a buffer destroyed under a
            # submitted command aborts the process inside ``wgpuQueueSubmit`` with a Rust
            # panic no ``except`` can catch. Same rule as ``GeometryCache._evict`` and the
            # bucket rotation in ``voxel_compute``. ``dispose`` is the only place this class
            # destroys -- at a teardown or at a target format switch, which is the stance
            # ``_dispose_raster`` takes for the compute backend one line above it in
            # ``set_target_format`` -- and growth is not such a moment: it happens inside a
            # frame, from ``_refresh_overlay``. The assignment below drops the last reference
            # the moment the grown buffer exists, and wgpu-py releases the native one after
            # the frames that still name it are done with them.
            self._capacity = max(needed, 8192)
            self._buffer = self._device.create_buffer(
                label="atree-debug-vertices",
                size=self._capacity,
                usage=wgpu_buffer_usage("VERTEX", "COPY_DST"),
            )
        if payload.size:
            self._queue.write_buffer(self._buffer, 0, payload.tobytes())
        if notes is not None:
            self.set_notes(notes)
        self._rebuilt += 1

    def draw(self, render_pass: Any, frame_group: Any, width: int, height: int) -> bool:
        """Record the overlay draws. Returns whether anything was recorded."""
        if self._disposed or not self.enabled or self._buffer is None:
            return False
        if not self._line_count and not self._label_count:
            return False
        try:
            group = self._ensure_group()
        except Exception as exc:  # pragma: no cover - device level failure
            self._remember_error("overlay resources (%s)" % exc)
            return False
        if self._uniform_size != (float(width), float(height)):
            self._write_uniform(width, height)
        drawn = False
        if self._line_count:
            render_pass.set_pipeline(self._pipeline("lines"))
            render_pass.set_bind_group(0, frame_group)
            render_pass.set_bind_group(1, group)
            render_pass.set_vertex_buffer(0, self._buffer)
            render_pass.draw(self._line_count, 1, 0, 0)
            drawn = True
        if self._label_count:
            render_pass.set_pipeline(self._pipeline("labels"))
            render_pass.set_bind_group(0, frame_group)
            render_pass.set_bind_group(1, group)
            render_pass.set_vertex_buffer(0, self._buffer)
            render_pass.draw(self._label_count, 1, self._line_count, 0)
            drawn = True
        if drawn:
            self._draws += 1
        return drawn

    def _remember_error(self, text: str) -> None:
        clean = str(text).replace("\n", " ")[:160]
        if clean not in self._errors and len(self._errors) < 8:
            self._errors.append(clean)

    def resize(self, width: int, height: int) -> None:
        """Force the viewport uniform to be rewritten on the next draw."""
        self._uniform_size = (0.0, 0.0)

    def stats(self) -> Dict[str, Any]:
        return {
            "layers": self.layers,
            "enabled": self.enabled,
            "lines": self._line_count // 2,
            "line_vertices": self._line_count,
            "glyphs": self._label_count // VERTS_PER_GLYPH,
            "bytes": int(self._capacity),
            "rebuilt": self._rebuilt,
            "draws": self._draws,
            "atlas": {
                key: self._atlas_info.get(key)
                for key in ("width", "height", "cell_width", "cell_height",
                            "glyph_count", "loaded_from")
            },
            "notes": list(self._notes),
            "errors": list(self._errors),
        }

    def dispose(self) -> None:
        if self._disposed:
            return
        self._disposed = True
        for resource in (self._buffer, self._uniform):
            if resource is not None:
                try:
                    resource.destroy()
                except Exception:
                    pass
        self._buffer = None
        self._uniform = None
        if self._atlas is not None:
            try:
                self._atlas.destroy()
            except Exception:
                pass
        self._atlas = None
        self._atlas_view = None
        self._atlas_sampler = None
        self._group = None
        self._layout = None
        self._pipelines.clear()


# ---------------------------------------------------------------------------
# wgpu helpers. Imported lazily so the pure geometry above stays device free.
# ---------------------------------------------------------------------------


def _wgpu_enum(cls: str, name: str, fallback: Any) -> Any:
    try:
        import wgpu

        return getattr(getattr(wgpu, cls), name)
    except Exception:
        return fallback


def wgpu_stage(name: str) -> int:
    return int(_wgpu_enum("ShaderStage", name, 0))


def wgpu_buffer_usage(*names: str) -> int:
    value = 0
    for name in names:
        value |= int(_wgpu_enum("BufferUsage", name, 0))
    return value


def wgpu_texture_usage(*names: str) -> int:
    value = 0
    for name in names:
        value |= int(_wgpu_enum("TextureUsage", name, 0))
    return value


def wgpu_buffer_binding_type(name: str) -> str:
    return str(_wgpu_enum("BufferBindingType", name.lower(), "uniform"))


def wgpu_texture_sample_type(name: str) -> str:
    return str(_wgpu_enum("TextureSampleType", name.lower(), "float"))


def wgpu_view_dimension(name: str) -> str:
    return str(_wgpu_enum("TextureViewDimension", name, "2d"))


def wgpu_sampler_binding_type(name: str) -> str:
    return str(_wgpu_enum("SamplerBindingType", name.lower(), "filtering"))
