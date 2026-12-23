"""Lightweight matrix helpers for building ``set_camera`` arguments.

Kept separate from ``atreeviewer.core.camera`` (owned by the core branch, which
holds the interactive ``OrbitCamera``) so the render package stays importable on
its own. These are pure numpy, no Qt, no wgpu.

Conventions used throughout the renderer, and what ``ViewerRenderer.set_camera``
expects:

* column vector matrices, ``clip = proj @ view @ model @ local``
* right handed world, camera looks along its local ``-Z``
* NDC depth in ``[0, 1]`` (the WebGPU convention), because the depth attachment
  is compared with ``less`` against a clear value of ``1.0``
* matrices are uploaded transposed by ``geometry.pack_*``, which is why the
  shaders can simply write ``Draw.transform * vec4(p, 1.0)``
"""

from __future__ import annotations

from typing import Sequence, Tuple

import numpy as np

#: Y is the up axis in the shipped assets (verified against the .atree bounds).
DEFAULT_UP = np.array([0.0, 1.0, 0.0], np.float32)

#: Depth policy, in the units :func:`depth_range` reads. ``NEAR_RATIO`` is a fraction
#: of the eye to content gap and ``FAR_RATIO`` multiplies the content radius, so the
#: range travels with the camera instead of being a property of one framed pose.
#: ``MIN_NEAR`` keeps a degenerate gap off a singular projection and ``MAX_DEPTH_RATIO``
#: caps how wide a range the depth attachment is asked to resolve, which is what stops a
#: close up from trading its depth resolution for banding.
NEAR_RATIO = 0.005
FAR_RATIO = 12.0
MIN_NEAR = 1.0e-4
MAX_DEPTH_RATIO = 1.0e4


def look_at(
    eye: Sequence[float],
    target: Sequence[float],
    up: Sequence[float] = DEFAULT_UP,
) -> np.ndarray:
    """Return a ``(4,4)`` float32 view matrix mapping world to camera space."""
    eye_v = np.asarray(eye, np.float32).reshape(3)
    center = np.asarray(target, np.float32).reshape(3)
    up_v = np.asarray(up, np.float32).reshape(3)
    forward = center - eye_v
    if np.linalg.norm(forward) < 1.0e-6:
        forward = np.array([0.0, 0.0, -1.0], np.float32)
    z_axis = -forward / np.linalg.norm(forward)
    if abs(float(np.dot(z_axis, up_v))) > 0.999:
        # Looking straight along the up vector: pick any perpendicular instead.
        up_v = np.array([0.0, 0.0, 1.0], np.float32) if abs(z_axis[1]) > 0.99 else np.array([0.0, 1.0, 0.0], np.float32)
    x_axis = np.cross(up_v, z_axis)
    x_norm = float(np.linalg.norm(x_axis))
    if x_norm < 1.0e-6:
        x_axis = np.array([1.0, 0.0, 0.0], np.float32)
        x_norm = 1.0
    x_axis = x_axis / x_norm
    y_axis = np.cross(z_axis, x_axis)
    matrix = np.eye(4, dtype=np.float32)
    matrix[0, 0:3] = x_axis
    matrix[1, 0:3] = y_axis
    matrix[2, 0:3] = z_axis
    matrix[0, 3] = -float(np.dot(x_axis, eye_v))
    matrix[1, 3] = -float(np.dot(y_axis, eye_v))
    matrix[2, 3] = -float(np.dot(z_axis, eye_v))
    return matrix


def perspective(
    fov_y_deg: float = 50.0,
    aspect: float = 1.0,
    near: float = 0.01,
    far: float = 1000.0,
) -> np.ndarray:
    """Return a ``(4,4)`` float32 projection with NDC depth mapped to 0..1."""
    fov = float(np.deg2rad(fov_y_deg))
    f = 1.0 / float(np.tan(max(fov, 1.0e-6) * 0.5))
    near_f = float(near)
    far_f = float(far)
    matrix = np.zeros((4, 4), np.float32)
    matrix[0, 0] = f / max(aspect, 1.0e-6)
    matrix[1, 1] = f
    matrix[2, 2] = far_f / (near_f - far_f)
    matrix[2, 3] = (far_f * near_f) / (near_f - far_f)
    matrix[3, 2] = -1.0
    return matrix


def bounds_center_radius(bounds: np.ndarray) -> Tuple[np.ndarray, float]:
    """Return ``(center, radius)`` of a ``((min, max))`` bounds pair."""
    array = np.asarray(bounds, np.float32).reshape(2, 3)
    lo, hi = array[0], array[1]
    center = (lo + hi) * 0.5
    radius = float(np.linalg.norm(hi - lo) * 0.5)
    if radius <= 0.0:
        radius = 1.0
    return center, radius


def depth_range(
    distance: float,
    radius: float,
    near_ratio: float = NEAR_RATIO,
    far_ratio: float = FAR_RATIO,
    min_near: float = MIN_NEAR,
    max_ratio: float = MAX_DEPTH_RATIO,
) -> Tuple[float, float]:
    """Return ``(near, far)`` that holds a sphere of ``radius`` at ``distance``.

    ``distance`` is the eye to sphere centre gap. That is an orbit camera's own
    ``distance`` only while the camera looks at the sphere centre, so a caller whose
    camera has been dollied or panned has to pass the measured gap rather than the
    orbit number. The range grows with that gap and tightens again with it, which is
    what keeps a scene inside the clip planes at every wheel position instead of only
    at the pose it was framed from.

    The sphere is contained for any ``distance``: the near plane sits at a fraction of
    the gap and the far plane beyond its own radius, so the only geometry that can
    fall outside is closer than ``near`` -- the sliver the eye has moved inside.
    """
    gap = max(float(distance), float(min_near))
    reach = max(float(radius), 0.0)
    near = max(gap * float(near_ratio), float(min_near))
    far = max(gap + reach * float(far_ratio), near * 2.0)
    ceiling = float(max_ratio) if float(max_ratio) > 1.0 else 0.0
    if ceiling > 0.0 and far / near > ceiling:
        near = far / ceiling
    return near, far


def fit_view(
    bounds: np.ndarray,
    aspect: float = 1.6,
    fov_y_deg: float = 50.0,
    direction: Sequence[float] = (0.65, 0.45, 0.62),
    margin: float = 1.15,
    near_ratio: float = NEAR_RATIO,
    far_ratio: float = FAR_RATIO,
) -> Tuple[np.ndarray, np.ndarray, np.ndarray, float, float]:
    """Frame ``bounds`` and return ``(view, proj, eye, near, far)``.

    ``direction`` is the camera offset direction relative to the bounds center,
    normalized on input. ``margin`` leaves headroom so a mesh exactly on the
    bounds edge is still fully visible.

    ``margin`` is not ``core.camera.FIT_MARGIN`` and the two distances are not meant to
    agree. This one solves the frustum: ``radius / sin(half_fov)`` for the tighter of the
    vertical and horizontal cone, times the headroom, which lands near 1.36 box diagonals
    at the shipped 50 degree field. ``FIT_MARGIN`` (1.7) is the orbit camera's fixed
    multiple of the diagonal, and CONTRACT.md section 10 rules that ``OrbitCamera.fit`` owns
    the landing pose -- which is why a flight can land at a different distance than this
    function frames at, by ruling rather than by drift.
    """
    center, radius = bounds_center_radius(bounds)
    direction_v = np.asarray(direction, np.float32).reshape(3)
    norm = float(np.linalg.norm(direction_v))
    if norm < 1.0e-6:
        direction_v = np.array([0.0, 0.0, 1.0], np.float32)
    else:
        direction_v = direction_v / norm
    fov = float(np.deg2rad(fov_y_deg))
    # Fit both the vertical and the horizontal frustum, hence the min(sin) term.
    vertical = float(np.sin(fov * 0.5))
    horizontal = float(np.sin(np.arctan(np.tan(fov * 0.5) * max(aspect, 1.0e-6))))
    distance = radius / max(min(vertical, horizontal), 1.0e-6) * float(margin)
    eye = center + direction_v * np.float32(distance)
    near, far = depth_range(distance, radius, near_ratio=near_ratio, far_ratio=far_ratio)
    view = look_at(eye, center, DEFAULT_UP)
    proj = perspective(fov_y_deg, aspect, near, far)
    return view, proj, eye.astype(np.float32), near, far


def translate(offset: Sequence[float]) -> np.ndarray:
    matrix = np.eye(4, dtype=np.float32)
    matrix[0:3, 3] = np.asarray(offset, np.float32).reshape(3)
    return matrix


def scale(factor: float) -> np.ndarray:
    matrix = np.eye(4, dtype=np.float32)
    matrix[0, 0] = factor
    matrix[1, 1] = factor
    matrix[2, 2] = factor
    return matrix


def rotate_z(angle_deg: float) -> np.ndarray:
    angle = float(np.deg2rad(angle_deg))
    cosine = float(np.cos(angle))
    sine = float(np.sin(angle))
    matrix = np.eye(4, dtype=np.float32)
    matrix[0, 0] = cosine
    matrix[0, 1] = -sine
    matrix[1, 0] = sine
    matrix[1, 1] = cosine
    return matrix
