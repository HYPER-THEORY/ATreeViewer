"""CPU placeholder renderer for sessions that opt out of the wgpu path.

Owner: dev4. The class mirrors the contract section 4 ViewerRenderer surface
(set_items, set_camera, set_channel, set_materials, render, last_frame_ms,
resize, dispose) and additionally exposes read_rgba(), which is the second name
``HeadlessController._read_frame`` accepts -- the GPU renderer answers with
read_pixels(), so this alias is how a placeholder still gets its pixels
downloaded.

It splats projected vertices instead of rasterizing triangles: the point is not
visual quality, it is that the whole CLI plumbing (selection, representation
choice, channel, camera matrices, pixel download, PNG write) runs and produces
channel dependent pixels that tests can compare. Selecting it is explicit, via
--stub-renderer or ATREEVIEWER_RENDERER=stub, so a real frame and a placeholder
are never confused.

It chooses no representation: the controller hands it one item per drawn node
(``HeadlessController.render_items``), so which LOD a frame shows is the
controller's and the resource's answer, never this file's. A placeholder frame
therefore cannot hide a wrong level selection, and it cannot prove a right one
either -- it only proves the plumbing reached pixels.
"""

from __future__ import annotations

import time
from typing import Any, Dict, List, Optional, Sequence

import numpy as np

from . import protocol

BACKGROUND_TOP = np.array([0xBD, 0xC3, 0xC7], dtype=np.float32)
BACKGROUND_BOTTOM = np.array([0x2C, 0x3E, 0x50], dtype=np.float32)

#: palette per material index, high saturation and distinct so channel mixes show
MATERIAL_COLORS = np.array(
    [
        [255, 64, 64],
        [64, 255, 128],
        [64, 160, 255],
        [255, 208, 64],
        [208, 96, 255],
        [64, 255, 224],
    ],
    dtype=np.float32,
)

MAX_POINTS = 120000

#: The channels answered from the material table rather than from geometry. Every
#: material channel except ``world_normal``, which is a normal and reads the vertex
#: data: the stub has no normal map to perturb with. Derived from the protocol's split
#: so the stub cannot offer a channel the CLI does not list.
MATERIAL_LUT_CHANNELS = tuple(
    name for name in protocol.MATERIAL_CHANNELS if name != "world_normal"
)


def _gradient(height: int, width: int, view: Any = None, proj: Any = None) -> np.ndarray:
    """The contract 4.3 background of one camera, as ``(H, W, 4)`` float32.

    Taken from the shared CPU model rather than a screen locked ramp, so the
    placeholder agrees with what ``background.wgsl`` paints for the same view, dither
    included (contract 10.40). With no camera yet it draws the identity pose, which is
    what a renderer that was never handed one draws too.
    """
    try:
        from atreeviewer.render import background as _bgmodel

        rgb = _bgmodel.expected_bytes(height, width, view, proj)
    except Exception:
        rows = np.linspace(1.0, 0.0, num=max(1, int(height)), dtype=np.float64)
        t = np.repeat(rows[:, None, None], max(1, int(width)), axis=1)
        rgb = (BACKGROUND_BOTTOM[None, None, :] * (1.0 - t)
               + BACKGROUND_TOP[None, None, :] * t)
    frame = np.asarray(rgb, dtype=np.float32)
    alpha = np.full((int(height), int(width), 1), 255.0, dtype=np.float32)
    return np.concatenate([frame, alpha], axis=2)


def _value(obj: Any, name: str, default: Any = None) -> Any:
    if isinstance(obj, dict):
        return obj.get(name, default)
    return getattr(obj, name, default)


class StubRenderer(object):
    """Deterministic point splat renderer, no GPU and no Qt."""

    def __init__(self, device: Any = None, sample_format: str = "rgba8unorm", width: int = 64, height: int = 64) -> None:
        self.device = device
        self.sample_format = str(sample_format)
        self.width = int(width)
        self.height = int(height)
        self.channel = "vertex_normal"
        self.items: List[Any] = []
        self.view: Optional[np.ndarray] = None
        self.proj: Optional[np.ndarray] = None
        self.eye: Optional[np.ndarray] = None
        self.materials: Any = None
        self.drawn_points = 0
        self.drawn_items = 0
        self.frame_count = 0
        self._last_ms = 0.0
        self._frame: Optional[np.ndarray] = None

    # -- contract section 4 surface -------------------------------------------------

    def set_items(self, items: Sequence[Any]) -> None:
        self.items = list(items)

    def set_camera(self, view: np.ndarray, proj: np.ndarray, eye: np.ndarray) -> None:
        self.view = np.asarray(view, dtype=np.float32)
        self.proj = np.asarray(proj, dtype=np.float32)
        self.eye = np.asarray(eye, dtype=np.float32)

    def set_channel(self, name: str) -> None:
        self.channel = str(name)

    def set_materials(self, table: Any) -> None:
        self.materials = table

    def render(self) -> float:
        started = time.perf_counter()
        frame = _gradient(self.height, self.width, self.view, self.proj)
        points = 0
        drawn = 0
        if self.view is not None and self.proj is not None:
            for item in self.items:
                splat = self._splat(item)
                if splat is None:
                    continue
                colors, coords = splat
                if coords.size == 0:
                    continue
                points += int(coords.shape[0])
                drawn += 1
                frame = self._blit(frame, colors, coords)
        self._frame = np.clip(frame, 0.0, 255.0).astype(np.uint8)
        self.drawn_points = points
        self.drawn_items = drawn
        self.frame_count += 1
        self._last_ms = (time.perf_counter() - started) * 1000.0
        return self._last_ms

    def last_frame_ms(self) -> float:
        return self._last_ms

    def resize(self, width: int, height: int) -> None:
        self.width = int(width)
        self.height = int(height)
        self._frame = None

    def dispose(self) -> None:
        self.items = []
        self._frame = None

    # -- extras used by the CLI -------------------------------------------------------

    def read_rgba(self) -> np.ndarray:
        if self._frame is None:
            self.render()
        return self._frame

    def stats(self) -> Dict[str, Any]:
        return {
            "renderer": "stub",
            "items": len(self.items),
            "drawn_items": self.drawn_items,
            "drawn_points": self.drawn_points,
            "frames": self.frame_count,
            "channel": self.channel,
        }

    # -- internals -----------------------------------------------------------------------

    def _geometry(self, item: Any):
        geo = _value(item, "geo", None)
        if geo is None:
            geo = _value(item, "geometry", None)
        return geo

    def _splat(self, item: Any):
        geo = self._geometry(item)
        if geo is None:
            return None
        positions = np.asarray(_value(geo, "positions", np.zeros((0, 3), dtype=np.float32)), dtype=np.float32)
        if positions.ndim != 2 or positions.shape[0] == 0:
            return None
        transform = np.asarray(_value(item, "transform", np.eye(4, dtype=np.float32)), dtype=np.float32)
        if transform.shape == (3, 4):
            padded = np.eye(4, dtype=np.float32)
            padded[:3, :] = transform
            transform = padded
        if positions.shape[0] > MAX_POINTS:
            step = int(np.ceil(positions.shape[0] / float(MAX_POINTS)))
            positions = positions[::step]
            keep = np.arange(0, _value(geo, "positions", positions).shape[0], step)[: positions.shape[0]]
        else:
            keep = np.arange(positions.shape[0])
        hom = np.concatenate([positions, np.ones((positions.shape[0], 1), dtype=np.float32)], axis=1)
        world = hom @ transform.T.astype(np.float32)
        view = np.asarray(self.view, dtype=np.float32)
        clip = world @ view.T @ np.asarray(self.proj, dtype=np.float32).T
        w = clip[:, 3]
        valid = np.abs(w) > 1e-6
        ndc = np.zeros_like(clip)
        ndc[valid] = clip[valid] / w[valid, None]
        in_front = w > 0.0
        x = (ndc[:, 0] * 0.5 + 0.5) * self.width
        y = (1.0 - (ndc[:, 1] * 0.5 + 0.5)) * self.height
        inside = in_front & valid & (x >= 0) & (x < self.width) & (y >= 0) & (y < self.height)
        coords = np.stack([x[inside], y[inside]], axis=1).astype(np.int32)
        if coords.shape[0] == 0:
            return None
        colors = self._colors(geo, keep[inside])
        return colors, coords

    def _colors(self, geo: Any, indices: np.ndarray) -> np.ndarray:
        channel = self.channel
        normals = np.asarray(_value(geo, "normals", np.zeros((0, 3), dtype=np.float32)), dtype=np.float32)
        count = int(indices.shape[0])
        if channel == "vertex_normal" and normals.shape[0] >= int(indices.max()) + 1 and normals.shape[0] > 0:
            return np.clip(normals[indices] * 127.5 + 127.5, 0.0, 255.0)
        if channel == "vertex_tangent":
            tangents = np.asarray(_value(geo, "tangents", None), dtype=np.float32) if _value(geo, "tangents", None) is not None else None
            if tangents is not None and tangents.shape[0] > 0:
                return np.clip(tangents[indices, :3] * 127.5 + 127.5, 0.0, 255.0)
        if channel == "vertex_color":
            colors = _value(geo, "colors", None)
            if colors is not None:
                arr = np.asarray(colors, dtype=np.float32)
                if arr.ndim == 2 and arr.shape[0] > int(indices.max()):
                    arr = arr[indices] * 255.0
                    return np.clip(arr[:, :3], 0.0, 255.0)
        if channel.startswith("uv"):
            try:
                slot = int(channel[2:])
            except ValueError:
                slot = 0
            uv_sets = _value(geo, "uv_sets", []) or []
            if slot < len(uv_sets):
                uv = np.asarray(uv_sets[slot], dtype=np.float32)
                if uv.ndim == 2 and uv.shape[0] > 0:
                    u = (uv[indices, 0] % 1.0) * 255.0
                    v = (uv[indices, 1] % 1.0) * 255.0
                    out = np.zeros((count, 3), dtype=np.float32)
                    out[:, 0] = u
                    out[:, 1] = v
                    out[:, 2] = 64.0
                    return np.clip(out, 0.0, 255.0)
        if channel == "material_id":
            slot = self._material_slot(_value(geo, "element_material", None), indices)
            return np.clip(MATERIAL_COLORS[slot % MATERIAL_COLORS.shape[0]], 0.0, 255.0)
        if channel == "world_normal":
            if normals.shape[0] > 0:
                q = np.round(normals[indices] * 3.0) / 3.0
                return np.clip(q * 127.5 + 127.5, 0.0, 255.0)
        if channel in MATERIAL_LUT_CHANNELS:
            slot = self._material_slot(_value(geo, "element_material", None), indices)
            lut = self._material_lut(channel)
            return np.clip(lut[slot % lut.shape[0]], 0.0, 255.0)
        if normals.shape[0] > 0:
            return np.clip(normals[indices] * 127.5 + 127.5, 0.0, 255.0)
        return np.full((count, 3), 200.0, dtype=np.float32)

    def _material_rows(self) -> List[Dict[str, Any]]:
        """The bound table as plain dicts, read the way the render layer reads it."""
        table = self.materials
        rows: List[Any] = []
        getter = getattr(table, "params", None)
        if callable(getter):
            try:
                count = len(table)
            except TypeError:
                count = 0
            for index in range(count):
                try:
                    rows.append(getter(index))
                except Exception:
                    rows.append(None)
        else:
            rows = list(_value(table, "materials", None) or _value(table, "entries", None) or [])
        out: List[Dict[str, Any]] = []
        for source in rows:
            if isinstance(source, dict):
                out.append(source)
                continue
            row: Dict[str, Any] = {}
            for key in ("base_color", "params"):
                value = _value(source, key, None)
                if value is not None:
                    row[key] = value
            out.append(row)
        return out or [{}]

    def _material_lut(self, channel: str) -> np.ndarray:
        """One color per material row for one channel, straight from the table.

        The parameter is named after the channel, with the ``_factor`` suffix the
        authored material graph uses, so a new slider needs no edit here. A channel
        with no scalar at all (``subsurface_color``: the stub has no translucency to
        read) paints black, which is what the GPU answers with too.
        """
        rows = self._material_rows()
        lut = np.zeros((max(1, len(rows)), 3), dtype=np.float32)
        for index, row in enumerate(rows):
            if channel == "base_color":
                base = row.get("base_color")
                color = (np.asarray(base, dtype=np.float32).reshape(-1)[:3] * 255.0
                         if base is not None
                         else np.full(3, 200.0, dtype=np.float32))
            else:
                params = row.get("params")
                params = params if isinstance(params, dict) else {}
                value = params.get(channel)
                if value is None:
                    value = params.get(channel + "_factor")
                color = np.zeros(3, dtype=np.float32) if value is None else np.full(
                    3, float(value) * 255.0, dtype=np.float32)
            lut[index, : min(3, int(color.size))] = color.reshape(-1)[:3]
        return lut

    @staticmethod
    def _material_slot(material: Any, indices: np.ndarray) -> np.ndarray:
        if material is None:
            return np.zeros(int(indices.shape[0]), dtype=np.int64)
        arr = np.asarray(material, dtype=np.int64).reshape(-1)
        if arr.size == 0:
            return np.zeros(int(indices.shape[0]), dtype=np.int64)
        # element_material is per triangle or per brick; spread it over vertices
        faces = np.clip(indices // 3, 0, arr.size - 1)
        return arr[faces]

    def _blit(self, frame: np.ndarray, colors: np.ndarray, coords: np.ndarray) -> np.ndarray:
        height, width = frame.shape[0], frame.shape[1]
        flat = np.zeros((height * width, 3), dtype=np.float32)
        flat[:] = frame[:, :, :3].reshape(-1, 3)
        # Paint order along the scanline, highest raster index first, so when two
        # 2x2 splats overlap the pixel belonging to the earlier coordinate keeps
        # that splat's colour and the frame is reproducible. This is the only
        # argsort in the placeholder and it is not an endpoint read: it orders
        # screen pixels of one item, never the ``lod_error`` ladder, so the ruling
        # that an LOD end is named by value does not reach it.
        order = np.argsort(-coords[:, 1] * width - coords[:, 0])
        for dx in (0, 1):
            for dy in (0, 1):
                px = coords[order, 0] + dx
                py = coords[order, 1] + dy
                ok = (px >= 0) & (px < width) & (py >= 0) & (py < height)
                idx = (py[ok] * width + px[ok]).astype(np.int64)
                flat[idx] = colors[order][ok][:, :3]
        frame = frame.copy()
        frame[:, :, :3] = flat.reshape(height, width, 3)
        return frame
