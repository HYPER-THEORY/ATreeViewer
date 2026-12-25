"""Advanced Render Pipeline (ARP) -- the experimental render path (owner dev1).

ARP is a side pipeline. Nothing in here runs unless the session switched it on, and
the shipped path in ``render/renderer.py`` does not call into it at all when it is
off, which is what keeps the recorded pixel baseline byte for byte.

Submodules are deliberately not imported here: ``params`` must stay importable on a
machine with no GPU and no GUI, and ``pipeline`` pulls in ``wgpu``. Import what you
use::

    from atreeviewer.render.advrender.params import defaults, coerce
    from atreeviewer.render.advrender.pipeline import AdvRenderPipeline

Contracts this package keeps:

* ``params`` is pure Python: no Qt, no wgpu, no numpy. It is the one place an ARP
  parameter, its range and its default are written down, and the panel, the CLI and
  the uniform packer all read it.
* ``abi``, ``ids`` and ``params`` stay Qt and wgpu free. Anything that names a device
  object lives in ``sources``, ``passes`` or ``pipeline``.
* ARP declares its own bind groups. ``shaders/arp_abi.wgsl`` is its include, not
  ``shaders/common.wgsl``: the shared prefix carries the group 0/1/2 convention ARP
  does not use. A pass that evaluates a material includes ``common.wgsl`` for its
  pure functions, which declare no bindings.
* The shared ``FrameUniform`` layout is not touched. ARP reads the light lanes 36..47
  that ``geometry.pack_frame_uniform`` already writes and that no shipped shader
  reads, and keeps everything else in ``ArpParams``.
* ARP is single sample. The shipped path keeps its 4x MSAA, and the one
  ``device.msaa_sample_count`` probe stays the only answer to "does this device take
  4x".
"""

from __future__ import annotations

__all__ = [
    "abi",
    "ao",
    "context",
    "hiz",
    "ids",
    "loader",
    "params",
    "pipeline",
    "post",
    "raster",
    "shadow",
    "sources",
    "stages",
]

#: ARP ABI version. Bumped when a lane in ``shaders/arp_abi.wgsl`` moves, so a
#: compiled pipeline outlives a layout change without being mistaken for the current
#: one. The shared ``render.ABI_VERSION`` covers ``FrameUniform``/``DrawParams`` and is
#: deliberately not moved by an ARP change: ARP adds blocks, it never edits those two.
ARP_ABI_VERSION = 1
