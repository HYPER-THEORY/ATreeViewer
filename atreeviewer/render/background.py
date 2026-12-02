"""Analytic CPU model of the sky/ground gradient (contract 4.3).

Single source of truth for what the sky/ground ramp must be for a given camera,
shared by the CLI frame statistics, the render acceptance tests and the harness.
``atreeviewer/render/shaders/background.wgsl`` is the pixel side of the same formula;
every number produced here has to round-trip to that shader within the test LSB
tolerance, otherwise the reference model and the renderer disagree.

The ramp is the one ImprovedAOBaker's preview draws (``BG_WGSL.fs_main``): the colour
at a pixel comes from the *elevation of that pixel's world space view ray* above the
world horizon,

    t = clamp(dot(normalize(ray_world), up) * 0.5 + 0.5, 0, 1)

so the gradient is an angle, not a screen position. The horizon is where ``t == 0.5``;
orbiting swings the ramp around it, looking down pushes the whole frame toward the
ground colour and looking up toward the sky colour, camera roll swings it sideways, and
how fast the ramp runs across the frame is set by the field of view, because a wider
frustum reaches a higher elevation at the same device coordinate.

``ray_world`` is never needed explicitly. The view matrix's rotation part is
orthonormal, so the dot product with world up can be taken in camera space, where the
ray through device coordinate ``(x, y)`` is

    ray_cam = (x / proj[0][0], y / proj[1][1], -1)

and world up in camera space is column 1 of the view matrix. The shader writes that
pair as ``ray_cam * proj[0][0] * proj[1][1]``, which is a positive multiple of the same
direction and therefore the same normalised ray, which keeps it free of divisions.

With ``view`` and ``proj`` left at the identity the model describes the frame a fresh
renderer draws, which is the pose every "no camera" caller means. That pose is a 90 by
90 degree frustum, so it reads ``t = 0.5 + 0.5 * ndc_y / sqrt(1 + ndc_y * ndc_y)`` down
the centre column: ``[168, 175, 182]`` at the top row, the arithmetic midpoint
``[116, 128, 139]`` on the horizon and ``[65, 82, 97]`` at the bottom. This is where the
elevation model differs from the band model it replaces: no finite field of view puts
the frame edge at the zenith, so the literal ``#bdc3c7`` and ``#2c3e50`` endpoints are
the constants of the mix rather than bytes a level pose reaches.
"""

from __future__ import annotations

import numpy as np

SKY_TOP = (189, 195, 199)
GROUND_BOTTOM = (44, 62, 80)

def device_rows(height):
    """The ``(height,)`` device y of every row centre, top row first."""
    rows = np.arange(int(height), dtype=np.float64)
    return 1.0 - (2.0 * rows + 1.0) / float(max(int(height), 1))


def device_columns(width):
    """The ``(width,)`` device x of every column centre, left column first.

    Rows and columns flip differently: image row 0 is the top of the frame, which is
    device y ``+1``, while image column 0 is the left edge, which is device x ``-1``.
    """
    cols = np.arange(int(width), dtype=np.float64)
    return (2.0 * cols + 1.0) / float(max(int(width), 1)) - 1.0


def ray_basis(view, proj):
    """Return ``(up_cam, px, py)`` for a view/projection pair.

    ``up_cam`` is the unit world up axis expressed in camera axes, which is column 1 of
    the view matrix; a view with zero roll has it on the screen's vertical axis.
    ``px`` and ``py`` are the projection's clip scales, so the ray through device
    ``(x, y)`` runs along ``(x / px, y / py, -1)``.
    """
    v = np.asarray(view, dtype=np.float64).reshape(4, 4)
    p = np.asarray(proj, dtype=np.float64).reshape(4, 4)
    up = np.array([v[0, 1], v[1, 1], v[2, 1]], dtype=np.float64)
    length = float(np.linalg.norm(up))
    if length < 1.0e-6:
        up = np.array([0.0, 1.0, 0.0], dtype=np.float64)
    else:
        up = up / length
    return up, float(p[0, 0]), float(p[1, 1])


def horizon_ndc_y(view, proj):
    """The device y of the world horizon on the centre column, for a zero roll view.

    The centre column ray is ``(0, y / py, -1)``, and its elevation is zero where
    ``up_cam.y * y / py - up_cam.z == 0``, so ``y = up_cam.z * py / up_cam.y``. Zero for
    a level view, positive looking down, negative looking up. The band model this
    replaces put the whole ramp one screen unit wide around this line; the elevation
    model uses it as the ray equation does anyway, and it is kept because the horizon
    slide is the behaviour the acceptance gates point at.
    """
    up, _px, py = ray_basis(view, proj)
    if abs(up[1]) > 1.0e-6:
        return up[2] * py / up[1]
    return 0.0


def expected_t(height, view=None, proj=None, width=None, column=None):
    """The ``t`` the shader produces for one column, top row first.

    ``view``/``proj`` default to the identity, the pose of a renderer that was never
    given a camera. ``column`` selects the device x to sample, defaulting to the centre
    column, which is what every row-wise gate reads; unlike the band model the ramp now
    varies across the width, because the corner rays are further from the horizon than
    the centre rays are, so a caller that grades off centre columns has to say so.
    """
    v = np.eye(4) if view is None else view
    p = np.eye(4) if proj is None else proj
    up, px, py = ray_basis(v, p)
    ndc_y = device_rows(height)
    ndc_x = 0.0
    if column is not None:
        ndc_x = float(device_columns(int(width) if width else 1)[int(column)])
    elif width:
        ndc_x = float(device_columns(int(width))[int(width) // 2])
    # ray_cam * px * py, a positive multiple of (x / px, y / py, -1) for the
    # positive clip scales this projection always produces.
    ray = np.stack(
        (np.full(ndc_y.shape, ndc_x * py), ndc_y * px, -np.full(ndc_y.shape, px * py)),
        axis=1,
    )
    length = np.linalg.norm(ray, axis=1)
    elev = np.where(length > 1.0e-9, ray.dot(up) / np.maximum(length, 1.0e-9), 0.0)
    return np.clip(0.5 + 0.5 * elev, 0.0, 1.0)


def expected_pixels(height, width, view=None, proj=None):
    """The ``(height, width)`` ``t`` map of a whole frame, for off centre grading."""
    v = np.eye(4) if view is None else view
    p = np.eye(4) if proj is None else proj
    up, px, py = ray_basis(v, p)
    ndc_y = device_rows(height)[:, None]
    ndc_x = device_columns(width)[None, :]
    ray = np.empty((int(height), int(width), 3), dtype=np.float64)
    ray[:, :, 0] = ndc_x * py
    ray[:, :, 1] = ndc_y * px
    ray[:, :, 2] = -px * py
    length = np.maximum(np.linalg.norm(ray, axis=2), 1.0e-9)
    elev = np.where(length > 1.0e-9, (ray * up[None, None, :]).sum(axis=2) / length, 0.0)
    return np.clip(0.5 + 0.5 * elev, 0.0, 1.0)


def expected_rows(height, view=None, proj=None, width=None, column=None):
    """The ``(height, 3)`` rounded byte values of one column, top row first."""
    t = expected_t(height, view, proj, width, column)[:, None]
    sky = np.asarray(SKY_TOP, dtype=np.float64)
    ground = np.asarray(GROUND_BOTTOM, dtype=np.float64)
    return np.round(ground[None, :] * (1.0 - t) + sky[None, :] * t)
