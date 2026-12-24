"""Offscreen rendering: pixel readback with no window and no Qt.

Path chosen after measuring the alternatives on this machine:

* ``rendercanvas.offscreen.OffscreenRenderCanvas`` + ``get_wgpu_context()``
  works, but its bitmap context is created with a preferred format of
  ``rgba8unorm-srgb``, which gamma encodes whatever the shaders write. The
  renderer authors colors in display space, so that path needs the linearization
  flag and an extra copy.
* A renderer owned ``rgba8unorm`` texture plus ``copy_texture_to_buffer`` gives
  exactly the bytes the fragment stage wrote and needs no canvas object at all.

So ``offscreen.py`` always uses the second path and does not touch rendercanvas.
``ViewerRenderer.render_to_canvas`` remains available for the real Qt viewport.

Fixed 4x multisampling does not change that contract: the geometry pass resolves
into the same single sampled ``atree-color`` texture ``read_pixels`` copies, so the
array is still ``(H, W, 4)`` display-space bytes and a copy never names a
multisampled texture, which wgpu forbids. Only the values move, and only where the
samples straddle an edge: interiors and alpha stay bit identical while silhouettes
gain the blend of the covered subsamples (measured on a flat-shaded 240x160 cube
frame: 268 of 38400 pixels changed, none of them away from an edge, and the 16-step
color histogram grew from 11 colors to 23).

``bytes_per_row`` for a texture copy must be a multiple of 256. The readback
buffer is padded accordingly and the padding is sliced away after mapping, which
is the one detail that makes or breaks this on widths that are not multiples of
64 pixels.
"""

from __future__ import annotations

from typing import Any, Optional, Sequence, Tuple

import numpy as np

from .device import get_device
from .channels import DEFAULT_CHANNEL
from .renderer import OFFSCREEN_FORMAT, ViewerRenderer

#: Bytes per texture row required by wgpu to be a multiple of this.
ROW_ALIGNMENT = 256


def padded_stride(width: int, bytes_per_pixel: int = 4) -> int:
    """Return the aligned ``bytes_per_row`` for a readback of ``width`` pixels."""
    raw = int(width) * int(bytes_per_pixel)
    return ((raw + ROW_ALIGNMENT - 1) // ROW_ALIGNMENT) * ROW_ALIGNMENT


def make_renderer(
    width: int = 320,
    height: int = 240,
    sample_format: str = OFFSCREEN_FORMAT,
    device: Any = None,
    **kwargs: Any
) -> ViewerRenderer:
    """Create a renderer sized for offscreen work."""
    if device is None:
        device = get_device()[1]
    return ViewerRenderer(device, sample_format, int(width), int(height), **kwargs)


def render_to_array(
    renderer: ViewerRenderer,
    width: Optional[int] = None,
    height: Optional[int] = None,
    present: bool = True,
) -> np.ndarray:
    """Render the renderer's current state and return ``(H, W, 4)`` uint8.

    ``width``/``height`` override the renderer size when given. ``present``
    controls whether ``render()`` is called first; pass ``False`` to read back a
    target that was drawn earlier, which is how the "no redraw keeps the last
    frame" behaviour is verified.
    """
    if width or height:
        renderer.resize(
            int(width) if width else renderer.width,
            int(height) if height else renderer.height,
        )
    if present:
        renderer.render()
    pixels = renderer.read_pixels()
    expected = (renderer.height, renderer.width, 4)
    if tuple(pixels.shape) != expected:
        raise RuntimeError(
            "readback produced %s, expected %s" % (tuple(pixels.shape), expected)
        )
    return pixels


def render_scene(
    items: Sequence[Any],
    width: int = 320,
    height: int = 240,
    camera: Optional[Tuple[np.ndarray, np.ndarray, np.ndarray]] = None,
    channel: str = DEFAULT_CHANNEL,
    materials: Any = None,
    device: Any = None,
    background: bool = True,
    has_vertex_colors: Optional[bool] = None,
) -> Tuple[np.ndarray, ViewerRenderer]:
    """One shot helper used by tests and the CLI ``render`` command.

    Builds a renderer, uploads nothing extra, sets items/camera/channel/materials,
    renders and returns ``(pixels, renderer)``. The caller owns the renderer and
    must call ``dispose()``. ``has_vertex_colors`` is the asset's header answer, which
    the renderer hands to its cache and the cache applies to every upload -- pass it when
    the items came from a format 5 asset whose mesh colour field is the builder's white
    fill, so the picture is the one the asset authorised.
    """
    renderer = make_renderer(width, height, device=device,
                             has_vertex_colors=has_vertex_colors)
    renderer.set_background_enabled(background)
    renderer.set_channel(channel)
    if materials is not None:
        renderer.set_materials(materials)
    if camera is not None:
        renderer.set_camera(*camera)
    renderer.set_items(list(items))
    pixels = render_to_array(renderer)
    return pixels, renderer


def save_png(pixels: np.ndarray, path: str) -> str:
    """Write an ``(H, W, 4)`` uint8 array as a PNG and return the path."""
    from PIL import Image

    array = np.ascontiguousarray(np.asarray(pixels, np.uint8))
    if array.ndim == 2:
        array = array[:, :, None]
    if array.shape[2] == 4:
        mode = "RGBA"
    elif array.shape[2] == 3:
        mode = "RGB"
    else:
        array = np.repeat(array, 3, axis=2)
        mode = "RGB"
    import os

    # ``dirname`` rather than a split on ``/``: the CLI hands this a native path, and on
    # Windows ``r"C:\tmp\out.png"`` carries no slash at all, so the separator scan decided
    # there was no directory to make and ``Image.save`` raised FileNotFoundError.
    directory = os.path.dirname(path)
    if directory:
        os.makedirs(directory, exist_ok=True)
    Image.fromarray(array, mode).save(path)
    return path


def pixel_at(pixels: np.ndarray, x: int, y: int) -> Tuple[int, int, int, int]:
    """Return one pixel as a plain int tuple, for readable assertions.

    With 4x multisampling this is the resolved value, so on a silhouette edge it is
    the average of the covered subsamples rather than a color a fragment wrote.
    """
    row = pixels[int(y), int(x)]
    return (int(row[0]), int(row[1]), int(row[2]), int(row[3]))


def color_histogram(pixels: np.ndarray, quantize: int = 16) -> dict:
    """Count distinct quantized colors. Used to prove channels differ.

    Those distinct colors are per pixel, not per object, so the blends 4x
    multisampling leaves on the edges add bins: a frozen count baseline is a
    measurement of the antialiasing as much as of the scene.
    """
    array = np.asarray(pixels, np.uint8)[:, :, :3].astype(np.int32)
    quantized = (array // max(1, int(quantize))) * max(1, int(quantize))
    flat = quantized.reshape(-1, 3)
    packed = (flat[:, 0] << 16) | (flat[:, 1] << 8) | flat[:, 2]
    values, counts = np.unique(packed, return_counts=True)
    return {
        "%06x" % int(value): int(count)
        for value, count in zip(values.tolist(), counts.tolist())
    }


def summary(pixels: np.ndarray) -> str:
    """Short ASCII description of an image, handy in test output."""
    array = np.asarray(pixels, np.uint8)
    unique = len(color_histogram(array, 8))
    return "shape=%s mean=%s distinct_colors~%d" % (
        tuple(array.shape),
        np.round(array.reshape(-1, 4).mean(axis=0), 1).tolist(),
        unique,
    )
