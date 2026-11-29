"""UI-side facade protocol plus a self-contained fake implementation.

Ownership note: ``atreeviewer.core`` (dev1), ``atreeviewer.render`` (dev2) and
``atreeviewer.cli`` (dev4) are not merged into this branch.  Nothing in
``atreeviewer/ui`` may import them at module scope.  Instead the widgets talk to
an object satisfying :class:`ViewerFacade`, and this module ships a
:class:`FakeController` that produces the same shapes so the UI is testable
alone.

The protocol is intentionally structural (duck typed): :func:`facade_call`
tolerates a small set of alternative method names so the integration step does
not hinge on exact naming in dev4's controller.
"""

from __future__ import annotations

import math
import os
from typing import Any, Callable, Dict, Iterable, List, Optional, Sequence, Tuple

try:  # Python 3.8+ has Protocol in typing, keep a soft fallback anyway.
    from typing import Protocol
except ImportError:  # pragma: no cover - defensive for odd toolchains
    Protocol = object  # type: ignore


# ---------------------------------------------------------------------------
# asset path bootstrap
# ---------------------------------------------------------------------------

def assets_dir() -> str:
    """Directory holding ``yoshino_cherry_01`` test assets.

    TODO(dev3/integration): delete this helper once dev1's
    ``atreeviewer/_deps.py`` is merged and call ``_deps.assets_dir()`` from
    ``main_window`` instead.  It duplicates only the resolution order from
    CONTRACT.md section 7: ``ATREEVIEWER_ASSETS``, then the first existing
    ``assets/yoshino_cherry_01`` found while walking up from the package
    directory (worktrees are nested under the repository root), then the
    repository-root path anyway.
    """
    env = os.environ.get("ATREEVIEWER_ASSETS")
    if env:
        return env
    here = os.path.dirname(os.path.abspath(__file__))
    rel = os.path.join("assets", "yoshino_cherry_01")
    current = here
    for _ in range(8):
        candidate = os.path.join(current, rel)
        if os.path.isdir(candidate):
            return candidate
        parent = os.path.dirname(current)
        if parent == current:
            break
        current = parent
    return os.path.join(os.path.dirname(os.path.dirname(here)), rel)


# ---------------------------------------------------------------------------
# protocol
# ---------------------------------------------------------------------------

class ViewerFacade(Protocol):
    """What the UI needs from a controller.

    All identifiers are plain ints and all payloads are plain dicts / lists so
    the boundary stays JSON friendly for the CLI protocol in CONTRACT.md
    section 6.
    """

    def load(self, path: str) -> Dict[str, Any]:
        ...

    @property
    def loaded_path(self) -> Optional[str]:
        ...

    def node_ids(self) -> List[int]:
        ...

    def node_info(self, node: int) -> Dict[str, Any]:
        ...

    def representations(self, node: int) -> List[Dict[str, Any]]:
        ...

    def bounds(self) -> Optional[Tuple[Sequence[float], Sequence[float]]]:
        ...

    def materials(self) -> List[Dict[str, Any]]:
        ...

    def set_material_map(self, index: int, kind: str, path: str) -> Dict[str, Any]:
        ...

    def set_alpha_clip(self, index: int, value: float) -> Dict[str, Any]:
        ...

    def set_selection(self, nodes: Sequence[int]) -> List[int]:
        ...

    def selected_nodes(self) -> List[int]:
        ...

    def stats(self) -> Dict[str, Any]:
        ...


def facade_call(target: Any, names: Sequence[str], *args: Any,
                **kwargs: Any) -> Any:
    """Call the first existing method out of ``names`` on ``target``.

    Returns ``None`` when the target implements none of them.  Used so a
    slightly different controller API surface degrades quietly instead of
    raising in the middle of a paint or click handler.
    """
    for name in names:
        fn = getattr(target, name, None)
        if callable(fn):
            return fn(*args, **kwargs)
    return None


def first_of(mapping: Dict[str, Any], names: Sequence[str], default: Any = None) -> Any:
    """Read the first present key out of ``mapping``."""
    for name in names:
        if name in mapping:
            return mapping[name]
    return default


# ---------------------------------------------------------------------------
# fallback camera
# ---------------------------------------------------------------------------

class FallbackOrbitCamera:
    """Orbit camera used when no core ``OrbitCamera`` has been injected.

    Mirrors the semantics required by CONTRACT.md section 5 and the reference
    implementation in ImprovedAOBaker: left drag orbits, middle drag pans,
    wheel dollies.  It keeps only spherical state plus a target point and
    exposes ``dirty`` so the viewport can stop rendering while idle.  The real
    core camera is preferred at integration time; both satisfy the same duck
    type (:meth:`orbit`, :meth:`pan`, :meth:`zoom`, :meth:`fit`,
    :attr:`dirty`).
    """

    def __init__(self) -> None:
        self.target: List[float] = [0.0, 0.0, 0.0]
        self.azimuth = 0.6
        self.elevation = 0.4
        self.distance = 4.0
        self.dirty = True
        self._min_distance = 0.001
        self._rotate_speed = 0.006
        self._pan_speed = 0.0035
        self._zoom_speed = 0.0015

    # ---- input ------------------------------------------------------------
    def orbit(self, dx: float, dy: float) -> None:
        self.azimuth += dx * self._rotate_speed
        self.elevation = _clamp(self.elevation + dy * self._rotate_speed,
                                -1.5533, 1.5533)
        self.dirty = True

    def pan(self, dx: float, dy: float) -> None:
        # Screen relative pan: right and up vectors derived from the current
        # spherical basis so dragging always follows the cursor.
        sa, ca = math.sin(self.azimuth), math.cos(self.azimuth)
        se, ce = math.sin(self.elevation), math.cos(self.elevation)
        right = (-ca, 0.0, sa)
        up = (sa * se, ce, -ca * se)
        k = self._pan_speed * self.distance
        self.target = [
            self.target[0] + (-dx * right[0] + dy * up[0]) * k,
            self.target[1] + (-dx * right[1] + dy * up[1]) * k,
            self.target[2] + (-dx * right[2] + dy * up[2]) * k,
        ]
        self.dirty = True

    def zoom(self, delta: float) -> None:
        self.distance = _clamp(self.distance * math.exp(-delta * self._zoom_speed),
                               self._min_distance, 1.0e7)
        self.dirty = True

    def fit(self, bounds: Sequence[Sequence[float]]) -> None:
        """Frame a ``((minx,miny,minz),(maxx,maxy,maxz))`` pair."""
        if not bounds or len(bounds) < 2:
            return
        lo, hi = list(bounds[0]), list(bounds[1])
        center = [(lo[i] + hi[i]) * 0.5 for i in range(3)]
        extent = max(abs(hi[i] - lo[i]) for i in range(3)) or 1.0
        self.target = center
        self.distance = extent * 1.6
        self.dirty = True

    # ---- derived state ----------------------------------------------------
    def eye(self) -> Tuple[float, float, float]:
        sa, ca = math.sin(self.azimuth), math.cos(self.azimuth)
        se, ce = math.sin(self.elevation), math.cos(self.elevation)
        return (self.target[0] + self.distance * ce * sa,
                self.target[1] + self.distance * se,
                self.target[2] + self.distance * ce * ca)

    def view_matrix(self) -> Any:
        """Column-vector look-at matrix, or ``None`` without numpy."""
        try:
            import numpy as np
        except Exception:  # pragma: no cover - numpy is a hard dep in practice
            return None
        eye = self.eye()
        fwd = _norm([self.target[0] - eye[0], self.target[1] - eye[1],
                     self.target[2] - eye[2]])
        up = [0.0, 1.0, 0.0]
        if abs(_dot(fwd, up)) > 0.999:
            up = [0.0, 0.0, 1.0]
        right = _norm(_cross(fwd, up))
        true_up = _cross(right, fwd)
        m = np.eye(4, dtype=np.float32)
        m[0, 0], m[0, 1], m[0, 2] = right[0], right[1], right[2]
        m[1, 0], m[1, 1], m[1, 2] = true_up[0], true_up[1], true_up[2]
        m[2, 0], m[2, 1], m[2, 2] = -fwd[0], -fwd[1], -fwd[2]
        m[0, 3] = -_dot(right, eye)
        m[1, 3] = -_dot(true_up, eye)
        m[2, 3] = _dot(fwd, eye)
        return m

    def consume_dirty(self) -> bool:
        """Return the dirty flag and clear it."""
        value = self.dirty
        self.dirty = False
        return value


def _clamp(v: float, lo: float, hi: float) -> float:
    return lo if v < lo else hi if v > hi else v


def _dot(a, b) -> float:
    return a[0] * b[0] + a[1] * b[1] + a[2] * b[2]


def _cross(a, b):
    return [a[1] * b[2] - a[2] * b[1],
            a[2] * b[0] - a[0] * b[2],
            a[0] * b[1] - a[1] * b[0]]


def _norm(a):
    length = math.sqrt(_dot(a, a)) or 1.0
    return [a[0] / length, a[1] / length, a[2] / length]


# ---------------------------------------------------------------------------
# fake controller
# ---------------------------------------------------------------------------

class FakeController:
    """Deterministic stand-in for ``HeadlessController``.

    Builds a binary BVH of ``node_count`` nodes where leaves carry voxel LODs
    plus a mesh and internal nodes carry only assembly-space voxel proxies, which
    matches the cluster semantics in CONTRACT.md section 2.  Selection,
    materials, tabs and stats are all in-memory so the UI suite needs no
    renderer, no GPU and no ``.atree`` file.
    """

    def __init__(self, node_count: int = 21, materials: Optional[int] = 2) -> None:
        self._path: Optional[str] = None
        self._selection: List[int] = []
        self._listeners: List[Callable[[List[int]], None]] = []
        self.load_count = 0
        self.selection_calls = 0
        self.nodes: Dict[int, Dict[str, Any]] = {}
        self.reps: Dict[int, List[Dict[str, Any]]] = {}
        self._cluster_seq = 0
        self.materials_list: List[Dict[str, Any]] = []
        if node_count > 0:
            self._build_tree(node_count)
        if materials:
            self.materials_list = [self._make_material(i) for i in range(materials)]

    # ---- construction -----------------------------------------------------
    def _make_material(self, index: int) -> Dict[str, Any]:
        return {
            "index": index,
            "name": "/Tree_Fake/Materials/TwoSided_Material_{0}".format(index),
            "base_color_map": "",
            "normal_map": "",
            "alpha_clip": 0.333,
            "two_sided": index % 2 == 0,
        }

    def _new_cluster(self, kind: str) -> int:
        self._cluster_seq += 1
        return self._cluster_seq

    def _build_tree(self, count: int) -> None:
        # A complete binary tree is filled level by level, then truncated.
        for node in range(count):
            self.nodes[node] = {
                "id": node,
                "parent": (node - 1) // 2 if node else None,
                "children": [],
                "is_leaf": True,
                "mip_level": int(math.floor(math.log2(node + 1))) if node >= 0 else 0,
                "lod_error": 0.0,
                "instance": None,
                "part": None,
                "representations": [],
            }
        for node in range(count):
            left = node * 2 + 1
            right = node * 2 + 2
            kids = [c for c in (left, right) if c < count]
            self.nodes[node]["children"] = kids
            self.nodes[node]["is_leaf"] = not kids
            if kids:
                # Internal BVH nodes get a coarser proxy LOD than their children.
                depth = self.nodes[node]["mip_level"]
                self.nodes[node]["lod_error"] = round(0.25 * (0.5 ** depth), 6)
                self.nodes[node]["instance"] = None
                self.nodes[node]["part"] = None
                self.reps[node] = self._voxel_reps(node, depth, leaf=False)
            else:
                depth = self.nodes[node]["mip_level"]
                self.nodes[node]["lod_error"] = round(0.25 * (0.5 ** depth), 6)
                self.nodes[node]["instance"] = node
                self.nodes[node]["part"] = node
                self.reps[node] = self._voxel_reps(node, depth, leaf=True)

    def _voxel_reps(self, node: int, depth: int, leaf: bool) -> List[Dict[str, Any]]:
        levels = max(1, 3 - (depth % 3))
        # CONTRACT.md section 2: part voxel levels live in part space, BVH node
        # voxel clusters are assembly space proxies and take no instance
        # transform.  The UI must forward this so dev2 can pick a transform.
        space = "part" if leaf else "assembly"
        out: List[Dict[str, Any]] = []
        # Coarse to fine, exactly the ordering rule in CONTRACT.md section 3.
        for step in range(levels, 0, -1):
            err = round(0.25 * (0.5 ** (depth + step)), 6)
            cluster = self._new_cluster("voxel")
            out.append({
                "node": node,
                "cluster": cluster,
                "kind": "voxel",
                "space": space,
                "lod_error": err,
                "label": "node {0} voxel LOD {1} ({2:.4f})".format(node, step, err),
            })
        if leaf:
            cluster = self._new_cluster("mesh")
            out.append({
                "node": node,
                "cluster": cluster,
                "kind": "mesh",
                "space": "part",
                "lod_error": 0.0,
                "label": "node {0} mesh".format(node),
            })
        return out

    # ---- facade API -------------------------------------------------------
    def load(self, path: str) -> Dict[str, Any]:
        self._path = path
        self.load_count += 1
        return self.summary()

    @property
    def loaded_path(self) -> Optional[str]:
        return self._path

    def node_ids(self) -> List[int]:
        return sorted(self.nodes)

    def node_info(self, node: int) -> Dict[str, Any]:
        info = self.nodes.get(node)
        if info is None:
            return {
                "id": node, "parent": None, "children": [], "is_leaf": False,
                "mip_level": 0, "lod_error": 0.0, "instance": None,
                "part": None, "representations": [],
            }
        out = dict(info)
        out["representation_count"] = len(self.reps.get(node, []))
        return out

    def representations(self, node: int) -> List[Dict[str, Any]]:
        return list(self.reps.get(node, []))

    def bounds(self) -> Optional[Tuple[Sequence[float], Sequence[float]]]:
        if not self.nodes:
            return None
        return ((-1.0, 0.0, -1.0), (1.0, 2.0, 1.0))

    def materials(self) -> List[Dict[str, Any]]:
        return [dict(m) for m in self.materials_list]

    def set_material_map(self, index: int, kind: str, path: str) -> Dict[str, Any]:
        material = self._material(index)
        key = "base_color_map" if kind in ("bc", "base_color", "base_color_map") else "normal_map"
        material[key] = path
        return dict(material)

    def set_alpha_clip(self, index: int, value: float) -> Dict[str, Any]:
        material = self._material(index)
        material["alpha_clip"] = float(_clamp(value, 0.0, 1.0))
        return dict(material)

    def _material(self, index: int) -> Dict[str, Any]:
        for material in self.materials_list:
            if material["index"] == index:
                return material
        raise KeyError("no material {0}".format(index))

    def add_selection_listener(self, callback: Callable[[List[int]], None]) -> None:
        if callback not in self._listeners:
            self._listeners.append(callback)

    def set_selection(self, nodes: Sequence[int]) -> List[int]:
        self.selection_calls += 1
        self._selection = sorted({int(n) for n in nodes})
        for listener in list(self._listeners):
            listener(list(self._selection))
        return list(self._selection)

    def selected_nodes(self) -> List[int]:
        return list(self._selection)

    def stats(self) -> Dict[str, Any]:
        return {
            "path": self._path or "",
            "nodes": len(self.nodes),
            "leaf_nodes": sum(1 for n in self.nodes.values() if n["is_leaf"]),
            "clusters": self._cluster_seq,
            "materials": len(self.materials_list),
            "selected": len(self._selection),
        }

    def summary(self) -> Dict[str, Any]:
        return {"format_version": 3, "container_version": 2, **self.stats()}


class FakeRenderer:
    """Renderer double: counts frames and returns a monotonically rising ms.

    The UI only needs ``render() -> float``, ``resize``, ``set_channel`` and
    ``dispose`` from dev2's ``ViewerRenderer``; the idle logic in the viewport is
    verified by watching :attr:`render_count`.
    """

    def __init__(self, frame_ms: float = 4.0) -> None:
        self.render_count = 0
        self.dispose_count = 0
        self.resize_count = 0
        self.channels: List[str] = []
        self.items: List[Any] = []
        self._frame_ms = frame_ms
        self.disposed = False

    def set_items(self, items: Sequence[Any]) -> None:
        self.items = list(items)

    def set_camera(self, view: Any, proj: Any, eye: Any) -> None:
        self.camera_seen = True

    def set_channel(self, name: str) -> None:
        self.channels.append(name)

    def set_materials(self, table: Any) -> None:
        self.materials_seen = True

    def render(self) -> float:
        self.render_count += 1
        self._frame_ms += 0.5
        return self._frame_ms

    def last_frame_ms(self) -> float:
        return self._frame_ms

    def resize(self, width: int, height: int) -> None:
        self.resize_count += 1

    def dispose(self) -> None:
        self.dispose_count += 1
        self.disposed = True


def default_available_channels(flags: Dict[str, Any]) -> List[str]:
    """Channel list for an asset capability dict.

    Mirrors ``atreeviewer.render.channels.available_channels`` so the viewport
    dropdown can be built before dev2 lands.  The real function is preferred at
    integration time; keeping the fallback here means the UI never has to import
    ``atreeviewer.render`` at module scope.
    """
    out = ["shade", "uv0"]
    if flags.get("has_tangents"):
        out.append("vertex_tangent")
    if flags.get("has_vertex_colors"):
        out.append("vertex_color")
    for index in range(1, int(flags.get("num_tex_coords", 0) or 0)):
        out.append("uv{0}".format(index))
    out.append("vertex_normal")
    if flags.get("base_color_map"):
        out.append("base_color")
    if flags.get("normal_map"):
        out.append("detailed_normal")
    return _order_channels(out)


_CHANNEL_ORDER = (
    "shade", "vertex_normal", "vertex_tangent", "vertex_color",
    "uv0", "uv1", "uv2", "uv3", "base_color", "detailed_normal",
)


def _order_channels(names: Iterable[str]) -> List[str]:
    unique = set(names)
    return [n for n in _CHANNEL_ORDER if n in unique]


def human_ms(value: float) -> str:
    """Format a millisecond reading for the overlay (fixed width, ASCII)."""
    return "{0:6.2f} ms".format(float(value))


def distance3(a: Sequence[float], b: Sequence[float]) -> float:
    return math.sqrt(sum((float(a[i]) - float(b[i])) ** 2 for i in range(3)))
