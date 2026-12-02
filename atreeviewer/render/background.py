"""Analytic CPU model of the background gradient (contract 4.3).

Single source of truth for what the sky/ground ramp must be for a given camera,
shared by the CLI frame statistics, the render acceptance tests and the harness.
``atreeviewer/render/shaders/background.wgsl`` is the pixel side of the same
formula; every number produced here has to round-trip to that shader within the
test LSB tolerance, otherwise the reference model and the renderer disagree.

The ramp is a straight band in device space anchored to the world:

* ``dir`` is the screen direction of world up, i.e. the normalised ``(x, y)`` pair
  of column 1 of the view matrix (world up expressed in camera axes). A view with
  zero roll has ``view[1].x == 0`` and ``view[1].y > 0``, so ``dir == (0, 1)`` and
  the band is purely vertical.
* ``horizon`` is the device y of the world horizon, where the view ray is exactly
  horizontal. It is zero for a level view, positive when the camera looks down and
  negative when it looks up, so the whole band slides with pitch while keeping its
  slope. Solving ``dot(ray_dir, view[1]) == 0`` for the centre column gives
  ``horizon = view[1].z * proj[1][1] / view[1].y``.

``t`` then runs the full ground to sky ramp over one screen unit of ``dir``, exactly
as ``0.5 * (ndc_y + 1)`` did before, so a level view reproduces the historical
screen locked image byte for byte.
"""

from __future__ import annotations

import numpy as np

SKY_TOP = (189, 195, 199)
GROUND_BOTTOM = (44, 62, 80)


def band_params(view, proj):
    """Return ``(dir_xy, horizon)`` for a view/projection pair."""
    v = np.asarray(view, dtype=np.float64).reshape(4, 4)
    p = np.asarray(proj, dtype=np.float64).reshape(4, 4)
    # Column 1 of the view matrix is the world up axis in camera space.
    ux, uy, uz = float(v[0, 1]), float(v[1, 1]), float(v[2, 1])
    length = (ux * ux + uy * uy) ** 0.5
    if length < 1.0e-6:
        dx, dy = 0.0, 1.0
    else:
        dx, dy = ux / length, uy / length
    ky = float(p[1, 1])
    if ky > 1.0e-6 and abs(uy) > 1.0e-6:
        horizon = uz * ky / uy
    else:
        horizon = 0.0
    return (dx, dy), horizon


def expected_t(height, view=None, proj=None):
    """The ``t`` value the shader produces for the centre pixel of every row.

    ``view``/``proj`` default to the identity, i.e. a level view, which reproduces
    the historical ``t = 1 - (2r + 1) / (2 * height)`` ramp exactly.
    """
    rows = np.arange(height, dtype=np.float64)
    # A pixel centre at row r of H rows sits at device y 1 - (2r + 1) / H, so the
    # level ramp t = 0.5 * (ndc_y + 1) = 1 - (2r + 1) / (2H), the historical model.
    ndc_y = 1.0 - (2.0 * rows + 1.0) / float(max(height, 1))
    if view is None:
        return 0.5 + 0.5 * ndc_y
    (dx, dy), horizon = band_params(view, proj if proj is not None else np.eye(4))
    # The centre column has ndc_x == 0, so only dy contributes. The band is constant
    # across the width whenever dir is vertical (zero roll), which every tested
    # look-at / orbit camera satisfies.
    return np.clip(0.5 + 0.5 * (dy * ndc_y - horizon), 0.0, 1.0)


def expected_rows(height, view=None, proj=None):
    """The ``(height, 3)`` rounded byte values of the centre column, top row first."""
    t = expected_t(height, view, proj)[:, None]
    sky = np.asarray(SKY_TOP, dtype=np.float64)
    ground = np.asarray(GROUND_BOTTOM, dtype=np.float64)
    return np.round(ground[None, :] * (1.0 - t) + sky[None, :] * t)
