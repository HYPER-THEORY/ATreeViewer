"""HeadlessController: the single programmatic facade of ATreeViewer.

Owner: dev4. Every command of contract section 6 is one method here, and the GUI
(dev/3) is expected to drive exactly the same object, so a behaviour proven from
the CLI is proven for the GUI as well.

Backend policy: contract sections 3, 4 and 5 are owned by dev1, dev2 and dev3 and
are not merged into this branch yet. The controller therefore resolves each
collaborator lazily through ``_import_module`` and keeps a private reader
(``_fallback``) so the CLI is testable alone. Nothing here imports Qt, and a
missing or half finished sibling package degrades into an explicit error string
in the reply envelope, never into an ImportError that kills the session.
"""

from __future__ import annotations

import importlib
import os
import sys
import time
from typing import Any, Callable, Dict, List, Optional, Sequence, Tuple

import numpy as np

from atreeviewer.cli import protocol
from atreeviewer.cli.protocol import CommandError

_FALLBACK = "atreeviewer.cli._fallback"


def _import_module(dotted: str) -> Optional[Any]:
    """Import a module, returning None when it is absent or incomplete."""
    try:
        return importlib.import_module(dotted)
    except Exception:  # pragma: no cover - depends on sibling branches
        return None


def _first_available(dotted_names: Sequence[str]) -> Tuple[Optional[Any], Optional[str]]:
    for dotted in dotted_names:
        module = _import_module(dotted)
        if module is not None:
            return module, dotted
    return None, None


class Selection(object):
    """Ordered set of node indices plus the per node representation choice."""

    def __init__(self) -> None:
        self._nodes: List[int] = []
        self._picks: Dict[int, int] = {}

    def nodes(self) -> List[int]:
        return list(self._nodes)

    def clear(self) -> None:
        self._nodes = []
        self._picks = {}

    def add(self, node: int, replace: bool = False) -> None:
        if replace:
            self._nodes = []
            self._picks = {}
        if node not in self._nodes:
            self._nodes.append(int(node))

    def discard(self, node: int) -> bool:
        if node in self._nodes:
            self._nodes.remove(int(node))
            self._picks.pop(int(node), None)
            return True
        return False

    def pick(self, node: int) -> Optional[int]:
        return self._picks.get(int(node))

    def set_pick(self, node: int, cluster: int) -> None:
        self._picks[int(node)] = int(cluster)

    def forget(self, node: int) -> None:
        self.discard(node)


class HeadlessController(object):
    """Session state and the whole command surface."""

    #: commands that are meaningless before an asset is loaded
    REQUIRES_ASSET = (
        "info",
        "nodes",
        "representations",
        "select",
        "unselect",
        "pick",
        "channel",
        "camera",
        "render",
        "material",
    )

    def __init__(self, renderer: Optional[Any] = None) -> None:
        self.resource: Optional[Any] = None
        self.resource_backend: str = "none"
        self.path: Optional[str] = None
        self.last_error: str = ""
        self.selection = Selection()
        self.channel: str = "shade"
        self.renderer: Optional[Any] = renderer
        self.renderer_backend: str = "injected" if renderer is not None else self._probe_renderer()
        self.tabs: List[Dict[str, Any]] = []
        self.layout: str = "tabs"
        self._listeners: List[Callable[[str, Dict[str, Any]], None]] = []
        self._camera: Optional[Any] = None
        self._materials: List[Dict[str, Any]] = []
        self._next_tab = 0
        self._counters: Dict[str, int] = {}
        self._timings: Dict[str, float] = {}
        self._peaks: Dict[str, float] = {}
        self._loads = 0
        self._renders = 0
        self._errors = 0
        self._session_start = time.time()
        self._stats: Dict[str, float] = {}

    # -- collaborator resolution ------------------------------------------------

    def _resource_loader(self):
        module, dotted = _first_available(("atreeviewer.core.resource", "atreeviewer.core"))
        if module is not None and hasattr(module, "AtreeResource"):
            return module.AtreeResource, dotted
        fallback = importlib.import_module(_FALLBACK)
        return fallback.FallbackResource, _FALLBACK

    def _camera_class(self):
        module, dotted = _first_available(("atreeviewer.core.camera",))
        if module is not None and hasattr(module, "OrbitCamera"):
            return module.OrbitCamera, dotted
        fallback = importlib.import_module(_FALLBACK)
        return fallback.OrbitCamera, _FALLBACK

    def _channels_module(self):
        module, _ = _first_available(("atreeviewer.render.channels",))
        if module is not None and hasattr(module, "available_channels"):
            return module.available_channels, "atreeviewer.render.channels"
        return None, None

    def _probe_renderer(self) -> str:
        if os.environ.get("ATREEVIEWER_RENDERER", "").strip().lower() == "stub":
            return "stub"
        module, _ = _first_available(("atreeviewer.render.renderer",))
        if module is not None and hasattr(module, "ViewerRenderer"):
            return "wgpu"
        return "none"

    def backends(self) -> Dict[str, str]:
        return {
            "resource": self.resource_backend,
            "camera": self._camera_class()[1],
            "renderer": self.renderer_backend,
            "channels": self._channels_module()[1] or "internal",
            "python": ".".join(str(v) for v in sys.version_info[:3]),
        }

    # -- listener plumbing for the GUI ----------------------------------------

    def add_listener(self, callback: Callable[[str, Dict[str, Any]], None]) -> None:
        if callback not in self._listeners:
            self._listeners.append(callback)

    def remove_listener(self, callback: Callable[[str, Dict[str, Any]], None]) -> None:
        if callback in self._listeners:
            self._listeners.remove(callback)

    def notify(self, event: str, payload: Optional[Dict[str, Any]] = None) -> None:
        data = {} if payload is None else payload
        for listener in list(self._listeners):
            try:
                listener(event, data)
            except Exception as exc:  # a broken listener must not break a command
                self._counters["listener_errors"] = self._counters.get("listener_errors", 0) + 1
                self.last_error = "listener raised %s: %s" % (type(exc).__name__, exc)

    # -- asset ------------------------------------------------------------------

    def load(self, path: str) -> Dict[str, Any]:
        if not path:
            raise CommandError("load needs a path")
        loader, dotted = self._resource_loader()
        self.resource_backend = "core" if "core" in dotted else "fallback"
        started = time.perf_counter()
        try:
            resource = loader.load(path)
        except Exception as exc:
            self._errors += 1
            raise CommandError("%s: %s" % (type(exc).__name__, exc))
        elapsed = (time.perf_counter() - started) * 1000.0
        self.resource = resource
        self.path = os.path.abspath(str(path))
        self._loads += 1
        self._stats["last_load_ms"] = elapsed
        self.selection.clear()
        self._materials = self._build_materials(resource)
        camera_class, _ = self._camera_class()
        self._camera = camera_class()
        available = self.available_channels()
        if self.channel not in available:
            self.channel = available[0]
        self._reset_tabs()
        summary = self.summary()
        self.notify("loaded", {"path": self.path.replace("\\", "/"), "summary": summary})
        data = {
            "path": self.path.replace("\\", "/"),
            "backend": self.resource_backend,
            "load_ms": round(elapsed, 3),
            "nodes": summary.get("nodes"),
            "clusters": summary.get("clusters"),
            "voxel_clusters": summary.get("voxel_clusters"),
            "mesh_clusters": summary.get("mesh_clusters"),
            "leaf_nodes": summary.get("leaf_nodes"),
            "instances": summary.get("counts", {}).get("instances"),
            "materials": summary.get("material_names", []),
            "format_version": summary.get("format_version"),
            "container_version": summary.get("container_version"),
            "compressed": summary.get("compressed"),
            "num_tex_coords": summary.get("num_tex_coords"),
            "has_tangents": summary.get("has_tangents"),
            "has_vertex_colors": summary.get("has_vertex_colors"),
            "channels": available,
        }
        return data

    def _build_materials(self, resource: Any) -> List[Dict[str, Any]]:
        names = list(getattr(resource, "material_names", []) or [])
        table: List[Dict[str, Any]] = []
        for index, name in enumerate(names):
            table.append(
                {
                    "index": index,
                    "name": str(name),
                    "base_color_map": "",
                    "normal_map": "",
                    "alpha_clip": 0.333,
                    "used_by_voxels": bool((int(getattr(resource, "voxel_materials_mask", 0) or 0) >> index) & 1),
                }
            )
        return table

    def _reset_tabs(self) -> None:
        self.tabs = []
        self._next_tab = 0
        for kind, title in (("hierarchy", "hierarchy"), ("viewport", "viewport"), ("material", "materials")):
            self.tabs.append({"index": self._next_tab, "kind": kind, "title": title, "visible": True})
            self._next_tab += 1

    def require_resource(self) -> Any:
        if self.resource is None:
            raise CommandError("no asset loaded, run 'load <path>' first")
        return self.resource

    def _check_node(self, resource: Any, node: int) -> int:
        total = int(resource.node_count())
        index = int(node)
        if not 0 <= index < total:
            raise CommandError("node %d is out of range, the asset has %d nodes" % (index, total))
        return index

    def summary(self) -> Dict[str, Any]:
        resource = self.require_resource()
        data = dict(resource.summary()) if hasattr(resource, "summary") else {}
        derived = self._derive_summary(resource)
        for key, value in derived.items():
            if data.get(key) in (None, "", (), []):
                data[key] = value
        data.setdefault("backend", self.resource_backend)
        data["backend"] = self.resource_backend if not data.get("backend") else data["backend"]
        if self.path:
            data["path"] = self.path.replace("\\", "/")
        return data

    def _derive_summary(self, resource: Any) -> Dict[str, Any]:
        """Header and hierarchy facts rebuilt from the public arrays.

        dev1 AtreeResource may or may not ship a summary() method, and the CLI must
        answer 'info' and 'load' identically either way, so everything the commands
        report is recomputed here from contract section 3 names only.
        """

        out: Dict[str, Any] = {}

        def put(key: str, getter: Any) -> None:
            try:
                value = getter()
            except Exception:
                return
            if value is not None:
                out[key] = value

        for key in (
            "container_version",
            "format_version",
            "flags",
            "compressed",
            "builder_version",
            "payload_size",
            "num_materials",
            "num_tex_coords",
            "has_tangents",
            "has_vertex_colors",
            "normal_bits",
            "uv_bits",
            "voxel_materials_mask",
        ):
            put(key, lambda key=key: getattr(resource, key))
        put("material_names", lambda: list(resource.material_names))
        if "compressed" not in out and "flags" in out:
            # contract section 2: flags bit 0 is the lz4 frame marker
            out["compressed"] = bool(int(out["flags"]) & 1)
        put("bounds_min", lambda: [float(v) for v in resource.bounds_min])
        put("bounds_max", lambda: [float(v) for v in resource.bounds_max])
        put("lod_sphere", lambda: [float(v) for v in resource.lod_sphere])
        put("nodes", lambda: int(resource.node_count()))
        clusters = getattr(resource, "clusters", None)
        if clusters is not None:
            try:
                total = int(len(clusters))
                voxel = 0
                for index in range(total):
                    try:
                        voxel += 1 if resource.is_voxel_cluster(index) else 0
                    except Exception:
                        voxel += 0
                out["clusters"] = total
                out["voxel_clusters"] = voxel
                out["mesh_clusters"] = total - voxel
            except Exception:  # pragma: no cover - exotic cluster table
                pass
        try:
            out["leaf_nodes"] = int(sum(1 for i in range(int(resource.node_count())) if resource.is_leaf(i)))
        except Exception:  # pragma: no cover - node_count missing
            pass
        instances = getattr(resource, "instances", None)
        if instances is not None:
            try:
                out["instances"] = int(len(instances))
            except Exception:  # pragma: no cover - exotic instance table
                pass
        counts = getattr(resource, "counts", None)
        if isinstance(counts, dict):
            out["counts"] = dict(counts)
        else:
            merged: Dict[str, int] = {}
            for key in ("instances", "nodes", "clusters", "bricks", "voxel_clusters"):
                if key in out:
                    merged[key] = int(out[key])
            try:
                merged["bricks"] = int(len(resource.bricks))
            except Exception:  # pragma: no cover - bricks not exposed
                pass
            if merged:
                out["counts"] = merged
        return out

    # -- nodes and representations ----------------------------------------------

    def node_row(self, node: int) -> Dict[str, Any]:
        resource = self.require_resource()
        self._check_node(resource, node)
        row = resource.nodes[int(node)]
        return {
            "node": int(node),
            "leaf": bool(resource.is_leaf(int(node))),
            "child0": int(row["child0"]),
            "child1": int(row["child1"]),
            "instance": int(row["instance_index"]),
            "mesh_cluster": int(row["mesh_cluster_index"]),
            "voxel_clusters": resource.node_voxel_clusters(int(node)),
            "mip_level": int(row["mip_level"]),
            "lod_error": float(row["lod_error"]),
            "parent_lod_error": float(row["parent_lod_error"]),
            "representations": len(resource.representations(int(node))),
        }

    def nodes(self, limit: Optional[int] = None) -> Dict[str, Any]:
        resource = self.require_resource()
        total = int(resource.node_count())
        cap = total if limit is None else max(0, min(int(limit), total))
        items = [self.node_row(node) for node in range(cap)]
        return {"count": total, "shown": cap, "limit": limit, "items": items}

    def representations(self, node: int) -> List[Dict[str, Any]]:
        resource = self.require_resource()
        self._check_node(resource, node)
        reps = list(resource.representations(int(node)))
        chosen = self.selection.pick(int(node))
        out: List[Dict[str, Any]] = []
        for index, rep in enumerate(reps):
            item = dict(rep) if not isinstance(rep, dict) else dict(rep)
            item["index"] = index
            item.setdefault("node", int(node))
            if "label" not in item:
                item["label"] = "node %s %s cluster %s" % (node, item.get("kind", "?"), item.get("cluster", "?"))
            cluster = int(item.get("cluster", -1))
            item["selected"] = chosen == cluster if chosen is not None else index == len(reps) - 1
            out.append(item)
        return out

    def choose(self, node: int, ref: Any) -> Dict[str, Any]:
        """Resolve a representation by list index, cluster index or exact label.

        ``ref`` may be None, which selects the representation the viewer shows by
        default: the previously picked one if there is one, otherwise the finest
        level, which is the last entry of representations().
        """
        resource = self.require_resource()
        reps = self.representations(node)
        if not reps:
            raise CommandError("node %d has no representation" % int(node))
        match = None
        if ref is None:
            stored = self.selection.pick(int(node))
            for rep in reps:
                if stored is not None and int(rep.get("cluster", -1)) == int(stored):
                    match = rep
                    break
            if match is None:
                match = reps[-1]
            return self._apply_choice(int(node), match)
        text = str(ref).strip()
        for rep in reps:
            if text and str(rep.get("label", "")) == text:
                match = rep
                break
        if match is None:
            try:
                number = int(text, 0)
            except ValueError:
                raise CommandError("unknown representation '%s' for node %d" % (text, int(node)))
            if 0 <= number < len(reps):
                match = reps[number]
            else:
                for rep in reps:
                    if int(rep.get("cluster", -1)) == number:
                        match = rep
                        break
        if match is None:
            raise CommandError("representation '%s' does not belong to node %d" % (text, int(node)))
        return self._apply_choice(int(node), match)

    def _apply_choice(self, node: int, match: Dict[str, Any]) -> Dict[str, Any]:
        cluster = int(match["cluster"])
        previous = self.chosen_cluster(node)
        self.selection.set_pick(node, cluster)
        if node not in self.selection.nodes():
            self.selection.add(node)
        self.notify("pick", {"node": node, "cluster": cluster, "kind": match.get("kind")})
        return {
            "node": node,
            "cluster": cluster,
            "kind": str(match.get("kind", "")),
            "label": str(match.get("label", "")),
            "changed": previous != cluster,
        }

    def selected_nodes(self) -> List[int]:
        return self.selection.nodes()

    def set_selection(self, nodes: Sequence[int], toggle: bool = False) -> Dict[str, Any]:
        resource = self.require_resource()
        total = int(resource.node_count())
        for node in nodes:
            if not 0 <= int(node) < total:
                raise CommandError("node %d is out of range, the asset has %d nodes" % (int(node), total))
        if toggle:
            for node in nodes:
                if not self.selection.discard(int(node)):
                    self.selection.add(int(node))
        else:
            if nodes:
                self.selection.add(int(nodes[0]), replace=True)
                for node in list(nodes)[1:]:
                    self.selection.add(int(node))
            else:
                self.selection.clear()
        self.notify("selection", {"selected": self.selection.nodes()})
        return {"selected": self.selection.nodes()}

    def clear_selection(self) -> Dict[str, Any]:
        self.selection.clear()
        self.notify("selection", {"selected": []})
        return {"selected": []}

    def unselect(self, nodes: Sequence[int]) -> Dict[str, Any]:
        if not nodes:
            return self.clear_selection()
        for node in nodes:
            self.selection.discard(int(node))
        self.notify("selection", {"selected": self.selection.nodes()})
        return {"selected": self.selection.nodes()}

    def chosen_cluster(self, node: int) -> Optional[int]:
        resource = self.require_resource()
        pick = self.selection.pick(node)
        if pick is not None:
            return int(pick)
        reps = list(resource.representations(int(node)))
        if not reps:
            return None
        return int(reps[-1].get("cluster") if isinstance(reps[-1], dict) else getattr(reps[-1], "cluster"))

    def render_items(self) -> List[Dict[str, Any]]:
        """(node, cluster, geometry, transform) for every selected node."""
        if self.resource is None:
            return []
        items: List[Dict[str, Any]] = []
        for node in self.selection.nodes():
            cluster = self.chosen_cluster(int(node))
            if cluster is None:
                continue
            geometry = self.resource.geometry(int(cluster))
            try:
                space = self.resource.cluster_space(int(cluster))
            except Exception:
                space = str(getattr(geometry, "space", "part"))
            transform = np.eye(4, dtype=np.float32)
            if space == "part":
                transform = np.asarray(self.resource.node_transform(int(node)), dtype=np.float32)
            items.append({"node": int(node), "cluster": int(cluster), "geometry": geometry, "transform": transform, "space": space})
        return items

    # -- channels ----------------------------------------------------------------

    def available_channels(self) -> List[str]:
        if self.resource is None:
            return list(protocol.CHANNELS)
        probe, _ = self._channels_module()
        if probe is not None:
            try:
                names = [str(name) for name in probe(self.resource)]
                if names:
                    return names
            except Exception:
                pass
        resource = self.resource
        names = ["shade"]
        names.append("vertex_normal")
        if getattr(resource, "has_tangents", False):
            names.append("vertex_tangent")
        if getattr(resource, "has_vertex_colors", False):
            names.append("vertex_color")
        for index in range(int(getattr(resource, "num_tex_coords", 0) or 0)):
            names.append("uv%d" % index)
        names.extend(["base_color", "detailed_normal"])
        return [name for name in protocol.CHANNELS if name in names]

    def set_channel(self, name: str) -> Dict[str, Any]:
        if name not in protocol.CHANNELS:
            raise CommandError("unknown channel '%s', available: %s" % (name, " ".join(protocol.CHANNELS)))
        available = self.available_channels()
        if name not in available:
            missing = "the asset carries no tangents" if name == "vertex_tangent" else "uv set missing" if name.startswith("uv") else "asset lacks the attribute"
            raise CommandError("channel '%s' is not available: %s (available: %s)" % (name, missing, " ".join(available)))
        self.channel = name
        self.notify("channel", {"channel": name})
        return {"channel": name, "available": available}

    # -- camera --------------------------------------------------------------------

    @property
    def camera(self) -> Any:
        if self._camera is None:
            camera_class, _ = self._camera_class()
            self._camera = camera_class()
        return self._camera

    def drive_camera(self, action: str, args: Sequence[float]) -> Dict[str, Any]:
        self.require_resource()
        if action == "fit":
            self.camera.fit(self.resource.bounds_min, self.resource.bounds_max)
            self.notify("camera", {"action": "fit"})
            return {"action": "fit", "camera": self.camera.state()}
        if action not in ("orbit", "pan", "zoom"):
            raise CommandError("unknown camera action '%s', expected fit|orbit|pan|zoom" % action)
        need = 2 if action in ("orbit", "pan") else 1
        if len(args) < need:
            raise CommandError("camera %s needs %d number(s)" % (action, need))
        values = [float(v) for v in args[:need]]
        getattr(self.camera, action)(*values)
        self.notify("camera", {"action": action, "values": values})
        return {"action": action, "values": values, "camera": self.camera.state()}

    def camera_state(self) -> Dict[str, Any]:
        state = dict(self.camera.state())
        try:
            state["eye"] = [float(v) for v in self.camera.eye()]
        except Exception:
            pass
        return state

    # -- materials -----------------------------------------------------------------

    def material_list(self) -> Dict[str, Any]:
        return {"count": len(self._materials), "items": [dict(row) for row in self._materials]}

    def _material_row(self, index: int) -> Dict[str, Any]:
        if not self._materials:
            raise CommandError("no material table, load an asset first")
        if not 0 <= int(index) < len(self._materials):
            raise CommandError("material index %d out of range, the asset has %d materials" % (int(index), len(self._materials)))
        return self._materials[int(index)]

    def set_material_map(self, index: int, slot: str, path: str) -> Dict[str, Any]:
        row = self._material_row(index)
        if slot not in ("bc", "normal"):
            raise CommandError("material map slot must be bc or normal, got '%s'" % slot)
        if not path:
            raise CommandError("material map needs a path")
        resolved = os.path.abspath(path)
        if not os.path.isfile(resolved):
            raise CommandError("no such image file: %s" % resolved.replace("\\", "/"))
        key = "base_color_map" if slot == "bc" else "normal_map"
        row[key] = resolved.replace("\\", "/")
        self.notify("material", {"index": row["index"], "slot": slot, "path": row[key]})
        return {"index": row["index"], "name": row["name"], key: row[key]}

    def set_alpha_clip(self, index: int, value: float) -> Dict[str, Any]:
        row = self._material_row(index)
        if not 0.0 <= float(value) <= 1.0:
            raise CommandError("alpha_clip must be within 0..1, got %s" % value)
        row["alpha_clip"] = float(value)
        self.notify("material", {"index": row["index"], "alpha_clip": row["alpha_clip"]})
        return {"index": row["index"], "name": row["name"], "alpha_clip": row["alpha_clip"]}

    def material_table(self) -> List[Dict[str, Any]]:
        return [dict(row) for row in self._materials]

    # -- tabs and layout --------------------------------------------------------------

    def new_tab(self, kind: str, title: Optional[str] = None) -> Dict[str, Any]:
        if kind not in protocol.TABS:
            raise CommandError("unknown tab kind '%s', expected %s" % (kind, " ".join(protocol.TABS)))
        tab = {
            "index": self._next_tab,
            "kind": kind,
            "title": title if title else "%s %d" % (kind, self._next_tab),
            "visible": True,
        }
        self._next_tab += 1
        self.tabs.append(tab)
        self.notify("tabs", {"tabs": self.tab_list()})
        return {"tabs": self.tab_list(), "added": tab["index"]}

    def tab_list(self) -> List[Dict[str, Any]]:
        return [dict(tab) for tab in self.tabs]

    def _tab(self, index: int) -> Dict[str, Any]:
        for tab in self.tabs:
            if tab["index"] == int(index):
                return tab
        raise CommandError("no tab with index %d" % int(index))

    def set_tab_visible(self, index: int, visible: bool) -> Dict[str, Any]:
        tab = self._tab(index)
        tab["visible"] = bool(visible)
        self.notify("tabs", {"tabs": self.tab_list()})
        return {"tabs": self.tab_list(), "index": tab["index"], "visible": tab["visible"]}

    def set_layout(self, mode: str) -> Dict[str, Any]:
        if mode not in protocol.LAYOUTS:
            raise CommandError("unknown layout '%s', expected %s" % (mode, " ".join(protocol.LAYOUTS)))
        self.layout = mode
        self.notify("layout", {"layout": mode})
        return {"layout": mode}

    # -- rendering ----------------------------------------------------------------------

    def render(self, width: int, height: int, png_path: Optional[str] = None) -> Dict[str, Any]:
        self.require_resource()
        width = int(width)
        height = int(height)
        if not (1 <= width <= 8192 and 1 <= height <= 8192):
            raise CommandError("render size %dx%d is out of range 1..8192" % (width, height))
        items = self.render_items()
        if not items:
            raise CommandError("nothing selected, run 'select <node>' before render")
        if self.renderer is None and self.renderer_backend not in ("wgpu", "stub"):
            raise CommandError(
                "no renderer available: atreeviewer.render is not present on this branch "
                "and no renderer was injected (run with --stub-renderer for a CPU placeholder)"
            )
        renderer = self.renderer
        created = None
        if renderer is None:
            renderer = self._create_renderer(width, height)
            created = renderer
        else:
            resize = getattr(renderer, "resize", None)
            if resize is not None:
                try:
                    resize(width, height)
                except Exception as exc:
                    raise CommandError("renderer refused size %dx%d: %s" % (width, height, exc))
        try:
            self._push_to_renderer(renderer, items)
        except CommandError:
            raise
        except Exception as exc:
            raise CommandError("renderer refused the frame: %s: %s" % (type(exc).__name__, exc))
        started = time.perf_counter()
        try:
            elapsed = float(renderer.render())
        except Exception as exc:
            raise CommandError("render failed: %s: %s" % (type(exc).__name__, exc))
        total_ms = (time.perf_counter() - started) * 1000.0
        frame_ms = total_ms if total_ms < elapsed else total_ms
        self._renders += 1
        self._stats["last_render_ms"] = frame_ms
        payload: Dict[str, Any] = {
            "width": width,
            "height": height,
            "renderer": type(renderer).__name__,
            "backend": self.renderer_backend,
            "items": len(items),
            "gpu_ms": round(elapsed, 3),
            "ms": round(total_ms, 3),
            "channel": self.channel,
        }
        if png_path:
            try:
                payload["png"] = self._write_png(renderer, png_path, width, height)
            except Exception as exc:
                raise CommandError("could not write '%s': %s: %s" % (png_path, type(exc).__name__, exc))
        self.notify("rendered", payload)
        if created is not None:
            try:
                created.dispose()
            except Exception:
                pass
        return payload

    def _create_renderer(self, width: int, height: int) -> Any:
        if self.renderer_backend == "stub":
            from atreeviewer.cli import _stub_renderer

            return _stub_renderer.StubRenderer(None, "rgba8unorm", width, height)
        device_module, _ = _first_available(("atreeviewer.render.device",))
        renderer_module, _ = _first_available(("atreeviewer.render.renderer",))
        if device_module is None or renderer_module is None:
            raise CommandError("atreeviewer.render.device or atreeviewer.render.renderer is missing")
        adapter, device, queue = device_module.get_device()
        return renderer_module.ViewerRenderer(device, "rgba8unorm", width, height)

    def _push_to_renderer(self, renderer: Any, items: List[Dict[str, Any]]) -> None:
        if hasattr(renderer, "set_resources"):
            renderer.set_resources(self.resource)
        set_items = getattr(renderer, "set_items", None)
        if set_items is None:
            return
        prepared: List[Any] = []
        upload = getattr(renderer, "upload", None)
        geometry_module, _ = _first_available(("atreeviewer.render.geometry",))
        for item in items:
            geometry = item["geometry"]
            if upload is not None:
                prepared.append(upload(geometry, item["transform"], item["node"], item["cluster"]))
                continue
            if geometry_module is not None and hasattr(geometry_module, "RenderItem"):
                gpu = geometry
                cache = getattr(renderer, "geometry_cache", None)
                if cache is not None and hasattr(cache, "upload"):
                    gpu = cache.upload(geometry, item["transform"])
                prepared.append(geometry_module.RenderItem(geo=gpu, node=item["node"], cluster=item["cluster"]))
                continue
            prepared.append(item)
        set_items(prepared)
        set_camera = getattr(renderer, "set_camera", None)
        if set_camera is not None:
            view = np.asarray(self.camera.view_matrix(), dtype=np.float32)
            proj = np.asarray(self.camera.projection_matrix(), dtype=np.float32)
            eye = np.asarray(self.camera.eye(), dtype=np.float32)
            set_camera(view, proj, eye)
        set_channel = getattr(renderer, "set_channel", None)
        if set_channel is not None:
            set_channel(self.channel)
        set_materials = getattr(renderer, "set_materials", None)
        if set_materials is not None and self._materials:
            set_materials(self._material_table_for_renderer())

    def _material_table_for_renderer(self) -> Any:
        module, _ = _first_available(("atreeviewer.core.materials",))
        rows = self.material_table()
        if module is not None and hasattr(module, "MaterialTable"):
            try:
                return module.MaterialTable.from_dicts(rows)
            except Exception:
                pass
        return rows

    @staticmethod
    def _write_png(renderer: Any, png_path: str, width: int, height: int) -> str:
        frame = None
        for name in ("read_rgba", "read", "to_array", "download", "get_frame"):
            probe = getattr(renderer, name, None)
            if probe is not None:
                frame = probe()
                break
        if frame is None and hasattr(renderer, "rgba"):
            frame = renderer.rgba()
        if frame is None:
            raise CommandError("the active renderer cannot return pixels")
        array = np.asarray(frame, dtype=np.uint8)
        if array.ndim == 2:
            array = np.dstack([array, array, array, np.full(array.shape, 255, dtype=np.uint8)])
        if array.ndim != 3 or array.shape[2] not in (3, 4):
            raise CommandError("the renderer returned an array of shape %s, expected (H,W,3) or (H,W,4)" % (array.shape,))
        if array.shape[0] != height or array.shape[1] != width:
            if array.size != height * width * array.shape[2]:
                raise CommandError(
                    "the renderer returned %dx%d pixels, expected %dx%d" % (array.shape[1], array.shape[0], width, height)
                )
            array = array.reshape(height, width, array.shape[2])
        target = os.path.abspath(png_path)
        if os.path.dirname(target):
            os.makedirs(os.path.dirname(target), exist_ok=True)
        from PIL import Image

        Image.fromarray(array, mode="RGBA" if array.shape[-1] == 4 else "RGB").save(target)
        return target.replace("\\", "/")

    # -- stats ---------------------------------------------------------------------------

    def stats(self) -> Dict[str, Any]:
        return {
            "backends": self.backends(),
            "loaded": self.path.replace("\\", "/") if self.path else "",
            "channel": self.channel,
            "layout": self.layout,
            "tabs": len(self.tabs),
            "selected": self.selection.nodes(),
            "materials": len(self._materials),
            "loads": self._loads,
            "renders": self._renders,
            "errors": self._errors,
            "commands": dict(self._counters),
            "command_ms": {key: round(value, 3) for key, value in self._timings.items()},
            "command_peak_ms": {key: round(value, 3) for key, value in self._peaks.items()},
            "session_s": round(time.time() - self._session_start, 3),
            "camera": self.camera_state() if self._camera is not None else {},
            "counters_total": sum(self._counters.values()),
        }

    def dispose(self) -> None:
        if self.renderer is not None and hasattr(self.renderer, "dispose"):
            try:
                self.renderer.dispose()
            except Exception:
                pass
        self.resource = None
        self._listeners = []

    # -- dispatch --------------------------------------------------------------------------

    def execute(self, command: protocol.Command) -> Dict[str, Any]:
        name = command.name
        self._counters[name] = self._counters.get(name, 0) + 1
        started = time.perf_counter()
        try:
            result = self._dispatch(name, command)
        except CommandError:
            raise
        except Exception as exc:
            self._errors += 1
            raise CommandError("%s: %s" % (type(exc).__name__, exc))
        finally:
            elapsed = (time.perf_counter() - started) * 1000.0
            key = name
            self._timings[key] = round(self._timings.get(key, 0.0) + elapsed, 3)
            self._peaks[key] = round(max(self._peaks.get(key, 0.0), elapsed), 3)
        if name not in ("ping", "help"):
            self._stats["last_%s_ms" % name] = round(elapsed, 3)
        return result

    def _dispatch(self, name: str, command: protocol.Command) -> Dict[str, Any]:
        args = command.args
        if name == "ping":
            return {"pong": True, "clock": round(time.time(), 3), "backend": self.backends()["resource"]}
        if name == "load":
            command.require(1)
            return self.load(command.rest(0))
        if name == "info":
            self.require_resource()
            return self.summary()
        if name == "nodes":
            return self.nodes(command.int_at(0, "limit") if args else 20)
        if name == "representations":
            command.require(1)
            node = command.int_at(0, "node")
            return {"node": node, "items": self.representations(node)}
        if name == "select":
            return self.set_selection([command.int_at(i, "node") for i in range(len(args))])
        if name == "unselect":
            command.require(1)
            return self.unselect([command.int_at(i, "node") for i in range(len(args))])
        if name == "pick":
            self.require_resource()
            selected = self.selected_nodes()
            if len(args) >= 2:
                node = command.int_at(0, "node")
                return self.choose(node, " ".join(args[1:]))
            if len(args) == 1:
                if not selected:
                    raise CommandError("pick needs a node: pass '<node> <representation>' or select a node first")
                return self.choose(selected[-1], args[0])
            if not selected:
                raise CommandError("pick without arguments needs a selected node, run 'select <node>' first")
            return self.choose(selected[-1], None)
        if name == "channel":
            self.require_resource()
            if not args:
                return {"channel": self.channel, "available": self.available_channels(), "all": list(protocol.CHANNELS)}
            return self.set_channel(args[0])
        if name == "camera":
            command.require(1)
            values = []
            for arg in args[1:]:
                try:
                    values.append(float(arg))
                except ValueError:
                    raise CommandError("camera arguments after the action must be numbers, got '%s'" % arg)
            return self.drive_camera(args[0], values)
        if name == "render":
            command.require(2)
            png = command.rest(2) if len(args) > 2 else None
            return self.render(command.int_at(0, "width"), command.int_at(1, "height"), png)
        if name == "material":
            return self._dispatch_material(command)
        if name == "tab":
            return self._dispatch_tab(command)
        if name == "layout":
            command.require(1)
            return self.set_layout(args[0])
        if name == "stats":
            return self.stats()
        if name == "help":
            return {"text": protocol.help_text(args[0] if args else None)}
        if name == "quit":
            return {"bye": True}
        raise CommandError("command '%s' is not implemented" % name)

    def _dispatch_material(self, command: protocol.Command) -> Dict[str, Any]:
        self.require_resource()
        args = command.args
        if not args or args[0] == "list":
            return self.material_list()
        index = command.int_at(0, "material index")
        command.require(2)
        sub = args[1]
        if sub == "map":
            command.require(4)
            return self.set_material_map(index, args[2], command.rest(3))
        if sub == "alpha_clip":
            command.require(3)
            return self.set_alpha_clip(index, command.float_at(2, "alpha_clip"))
        if sub == "show":
            return {"index": index, "material": dict(self._material_row(index))}
        raise CommandError("unknown material subcommand '%s'" % sub)

    def _dispatch_tab(self, command: protocol.Command) -> Dict[str, Any]:
        args = command.args
        if not args or args[0] == "list":
            return {"tabs": self.tab_list()}
        sub = args[0]
        if sub == "new":
            command.require(2)
            return self.new_tab(args[1], args[2] if len(args) > 2 else None)
        if sub in ("hide", "show"):
            command.require(2)
            return self.set_tab_visible(command.int_at(1, "tab index"), sub == "show")
        raise CommandError("unknown tab subcommand '%s'" % sub)

    def run_line(self, line: str) -> List[Tuple[bool, str, Dict[str, Any], float, str]]:
        """Execute every command of one input line, returning raw reply tuples."""
        replies: List[Tuple[bool, str, Dict[str, Any], float, str]] = []
        try:
            commands = protocol.parse(line)
        except CommandError as exc:
            self._errors += 1
            words = line.strip().split()
            guess = words[0] if words else ""
            return [(False, guess, {}, 0.0, str(exc))]
        if not commands:
            return []
        for command in commands:
            timer = protocol.Timer()
            try:
                data = self.execute(command)
                replies.append((True, command.name, data, timer.ms(), ""))
            except CommandError as exc:
                self._errors += 1
                replies.append((False, command.name, {}, timer.ms(), str(exc)))
            if command.name == "quit":
                break
        return replies
