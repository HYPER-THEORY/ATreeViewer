"""Orbit camera for the viewport: left drag rotates, middle drag pans, wheel zooms.

Ported from the reference implementation in ``ImprovedAOBaker/ImprovedAOBaker.py``
(``OrbitCamera``, lines 1778..1853) with two changes: the default up axis is +Y,
which is what the shipped ``.atree`` assets use, and :meth:`OrbitCamera.fit`
takes the ``(2, 3)`` bounds block that ``AtreeResource.bounds`` and
``Geometry.bounds`` already produce.

This module is pure numpy so the CLI and the tests can drive a camera without a
window, and so the renderer stays free of Qt. The projection matrix is not built
here: depth range and clip conventions belong to the render layer.

Mouse mapping for the UI layer:
    left drag    -> ``rotate(dx, dy)`` with pixel deltas
    middle drag  -> ``pan(dx, dy)`` with pixel deltas
    wheel        -> ``zoom(angle_delta_y)``; positive zooms in
"""

from __future__ import annotations

import math
from typing import Optional, Sequence, Tuple

import numpy as np

from .errors import AtreeFormatError

YAW_SPEED = 0.01
PITCH_SPEED = 0.01
PITCH_LIMIT = 1.45
PAN_PIXELS_PER_FRUSTUM_HEIGHT = 1000.0
#: Vertical field of view the pan rate assumes, matching the renderer's default
#: ``fov_y_deg``. A different rate would make the model slide under the cursor at a
#: speed that does not belong to the image the user is looking at.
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


def _unit(vector, fallback):
    # type: (np.ndarray, np.ndarray) -> np.ndarray
    length = float(np.linalg.norm(vector))
    if length < 1e-9:
        return fallback.astype(np.float64)
    return (vector / length).astype(np.float64)


class OrbitCamera(object):
    """Target, distance, yaw and pitch around a look at point."""

    def __init__(self, up=None):
        # type: (Optional[Sequence[float]]) -> None
        self.set_up(np.asarray(DEFAULT_UP, dtype=np.float64) if up is None else up)
        self.target = np.zeros(3, dtype=np.float64)
        self.distance = float(DEFAULT_DISTANCE)
        self.yaw = float(DEFAULT_YAW)
        self.pitch = float(DEFAULT_PITCH)

    # ------------------------------------------------------------------
    # basis
    # ------------------------------------------------------------------
    def set_up(self, up):
        # type: (Sequence[float]) -> None
        """Switch the world up direction and rebuild the orbit basis."""
        vec = np.asarray(up, dtype=np.float64).reshape(3)
        if not np.all(np.isfinite(vec)):
            raise AtreeFormatError("camera up vector must be finite")
        self.up = _unit(vec, np.array([0.0, 1.0, 0.0], dtype=np.float64))
        reference = (
            np.array([1.0, 0.0, 0.0], dtype=np.float64)
            if abs(float(self.up[0])) < 0.9
            else np.array([0.0, 1.0, 0.0], dtype=np.float64)
        )
        self._right = _unit(np.cross(reference, self.up), reference)
        self._fwd = _unit(np.cross(self._right, self.up), self._right)

    def right(self):
        # type: () -> np.ndarray
        return self._right.copy()

    def forward(self):
        # type: () -> np.ndarray
        """Unit vector pointing from the eye to the target."""
        return -self.eye_dir()

    def eye_dir(self):
        # type: () -> np.ndarray
        """Unit vector from the target to the eye, in world coordinates."""
        cos_pitch = math.cos(self.pitch)
        sin_pitch = math.sin(self.pitch)
        cos_yaw = math.cos(self.yaw)
        sin_yaw = math.sin(self.yaw)
        return (
            (cos_pitch * cos_yaw) * self._right
            + (cos_pitch * sin_yaw) * self._fwd
            + sin_pitch * self.up
        )

    @property
    def eye(self):
        # type: () -> np.ndarray
        return self.target + self.eye_dir() * self.distance

    # ------------------------------------------------------------------
    # framing
    # ------------------------------------------------------------------
    def fit(self, bounds):
        # type: (object) -> OrbitCamera
        """Center on a bounds block and pull back far enough to hold it.

        ``bounds`` is a ``(2, 3)`` min/max array, as produced by
        ``AtreeResource.bounds`` or ``Geometry.bounds``, or a
        ``(bmin, bmax)`` pair.
        """
        bmin, bmax = _as_bounds(bounds)
        self.target = ((bmin + bmax) * 0.5).astype(np.float64)
        diagonal = float(np.linalg.norm(bmax - bmin))
        self.distance = float(max(diagonal * FIT_MARGIN, 1e-3))
        return self

    # ------------------------------------------------------------------
    # interaction
    # ------------------------------------------------------------------
    def rotate(self, dx, dy):
        # type: (float, float) -> None
        """Screen space drag in widget deltas, where y grows downwards.

        Right increases yaw and dragging down increases pitch, which is the sign
        pair a mouse drag arrives with.
        """
        self.yaw += float(dx) * YAW_SPEED
        self.pitch = float(
            min(max(self.pitch + float(dy) * PITCH_SPEED, -PITCH_LIMIT), PITCH_LIMIT)
        )

    def pan(self, dx, dy):
        # type: (float, float) -> None
        """Drag the scene with the cursor, scaled by the orbit distance.

        One pixel moves the target by ``PAN_PIXELS_PER_FRUSTUM_HEIGHT`` of the
        frustum height at the pivot, using the renderer's reference field of view.
        The window size is deliberately not an input: a pixel means the same
        fraction of the view here whatever the widget is, so a drag keeps its feel
        across a resize.
        """
        eye = self.eye
        forward = self.target - eye
        forward = _unit(forward, self._fwd * -1.0)
        right = _unit(np.cross(forward, self.up), self._right)
        up = np.cross(right, forward)
        scale = (
            self.distance
            * 2.0
            * math.tan(math.radians(PAN_REFERENCE_FOV_DEG) * 0.5)
            / PAN_PIXELS_PER_FRUSTUM_HEIGHT
        )
        self.target = self.target - right * (float(dx) * scale) + up * (float(dy) * scale)

    def zoom(self, delta):
        # type: (float) -> None
        """Wheel zoom; a positive delta moves the eye closer, zero leaves it put.

        A neutral event must not dolly: ``delta`` reaches here as a wheel step count
        or a raw pixel delta, and both carry zero for an axis that did not move.
        """
        step = float(delta)
        if step == 0.0:
            return
        factor = ZOOM_IN_FACTOR if step > 0 else ZOOM_OUT_FACTOR
        self.distance = float(min(max(self.distance * factor, MIN_DISTANCE), MAX_DISTANCE))

    # ------------------------------------------------------------------
    # matrices
    # ------------------------------------------------------------------
    def view_matrix(self):
        # type: () -> np.ndarray
        """(4, 4) float32 view matrix, gluLookAt layout, acts on column vectors."""
        eye = self.eye
        forward = self.target - eye
        forward = _unit(forward, self._fwd * -1.0)
        side = _unit(np.cross(forward, self.up), self._right)
        up = np.cross(side, forward)
        m = np.eye(4, dtype=np.float64)
        m[0, :3] = side
        m[1, :3] = up
        m[2, :3] = -forward
        m[0, 3] = -float(side @ eye)
        m[1, 3] = -float(up @ eye)
        m[2, 3] = float(forward @ eye)
        return m.astype(np.float32)

    def to_dict(self):
        # type: () -> dict
        return {
            "target": [float(v) for v in self.target],
            "distance": float(self.distance),
            "yaw": float(self.yaw),
            "pitch": float(self.pitch),
            "up": [float(v) for v in self.up],
        }

    def apply_dict(self, state):
        # type: (dict) -> None
        self.set_up(state.get("up", DEFAULT_UP))
        target = state.get("target")
        if target is not None:
            self.target = np.asarray(target, dtype=np.float64).reshape(3)
        self.distance = float(state.get("distance", self.distance))
        self.yaw = float(state.get("yaw", self.yaw))
        self.pitch = float(state.get("pitch", self.pitch))

    def __repr__(self):
        # type: () -> str
        return "OrbitCamera(target=%s dist=%.3f yaw=%.3f pitch=%.3f)" % (
            np.array2string(self.target, precision=3),
            self.distance,
            self.yaw,
            self.pitch,
        )


def _as_bounds(bounds):
    # type: (object) -> Tuple[np.ndarray, np.ndarray]
    if isinstance(bounds, (tuple, list)) and len(bounds) == 2 and _is_pair_of_vectors(bounds):
        bmin = np.asarray(bounds[0], dtype=np.float32).reshape(3)
        bmax = np.asarray(bounds[1], dtype=np.float32).reshape(3)
        return bmin, bmax
    arr = np.asarray(bounds, dtype=np.float32)
    if arr.shape == (2, 3):
        return arr[0].copy(), arr[1].copy()
    if arr.size == 6:
        flat = arr.reshape(6)
        return flat[:3].copy(), flat[3:].copy()
    raise AtreeFormatError("bounds must be (2, 3) or a (min, max) pair, got %r" % (arr.shape,))


def _is_pair_of_vectors(value):
    # type: (object) -> bool
    try:
        first = np.asarray(value[0], dtype=np.float32)
        second = np.asarray(value[1], dtype=np.float32)
    except (TypeError, ValueError):
        return False
    return first.size == 3 and second.size == 3


def default_camera(bounds=None):
    # type: (Optional[object]) -> OrbitCamera
    """An orbit camera aimed at +Y up, optionally fitted to a bounds block."""
    camera = OrbitCamera()
    if bounds is not None:
        camera.fit(bounds)
    return camera
