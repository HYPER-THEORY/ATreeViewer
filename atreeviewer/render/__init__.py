"""WGPU rendering layer for ATreeViewer (owner: dev2).

Submodules are deliberately not imported here: pulling in ``wgpu`` costs a
hundred milliseconds and ``atreeviewer.render.renderer`` is the module that
actually needs it. Import what you use::

    from atreeviewer.render.device import get_device
    from atreeviewer.render.renderer import ViewerRenderer

Contracts this package keeps:

* No Qt anywhere. ``import atreeviewer.render.renderer`` must succeed on a
  machine without PySide6 installed, and does.
* No runtime import of ``atreeviewer.core``. The core dataclasses the renderer
  consumes are mirrored in ``_fake.py`` for typing and tests only, guarded by
  ``TYPE_CHECKING``, so this branch is testable before core is merged.
* All colors are authored in display (sRGB) space. ``device.srgb_target_is_linearizing``
  and the ``srgb_target`` uniform make that correct on both ``rgba8unorm`` and
  ``bgra8unorm-srgb`` attachments.
"""

from __future__ import annotations

__all__ = [
    "camera_util",
    "channels",
    "device",
    "geometry",
    "materials_gpu",
    "offscreen",
    "renderer",
    "voxel",
]

#: Renderer ABI versions. Bumped when ``DrawParams``/``FrameUniform`` change so
#: a stale compiled pipeline cache (if one is ever added) can be invalidated.
#: The compute voxel backend's own blocks -- ``Screen`` and ``Counters``, which only
#: ``render/voxel_compute.py`` and the two shaders it loads agree on -- are private to
#: that pair and are not versioned here.
ABI_VERSION = 1
