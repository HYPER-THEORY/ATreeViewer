"""Bitmap font atlas for the debug overlay (owner dev2, contract 9.2 mip_label).

The overlay has to draw a handful of ASCII strings on top of the scene: a mip
level per node and the current selection. Bringing a text layout library or a
font file into the repository would cost more than the feature is worth, so the
atlas is generated at runtime from the font Pillow already ships.

Contract:

* the atlas covers exactly ASCII ``32..126``, 95 glyphs, one row, monospaced
  cells, so a glyph is addressed by index alone (``cell_u = index + 0.5``);
* the requested glyph height is ``TARGET_PIXEL_HEIGHT`` (13 px), which is the
  size the contract freezes for ``mip_label``;
* the atlas is single channel coverage: Pillow rasterizes white on black, and
  the red channel is what the shader samples, uploaded as ``r8unorm``;
* ``load_or_build`` prefers a file on disk and falls back to generating the
  atlas in memory, which is what keeps a machine without a writable cache
  directory working, and keeps the atlas out of version control;
* the result is deterministic for a given Pillow version: the same text always
  lands in the same cell.

Nothing here touches wgpu, so the tests can inspect the atlas without a device.
"""

from __future__ import annotations

import os
from typing import Any, Dict, List, Optional, Sequence, Tuple

#: First and last code point the atlas carries. ``126 - 32 + 1 == 95`` glyphs.
FONT_FIRST = 32
FONT_LAST = 126
GLYPH_COUNT = FONT_LAST - FONT_FIRST + 1
#: Requested glyph height in pixels, frozen by contract 9.2.
TARGET_PIXEL_HEIGHT = 13
#: Cell width padding, so neighbouring glyphs never bleed into each other when
#: the atlas is sampled with linear filtering at an integer scale.
CELL_PAD = 1
#: ``wgpu`` requires a texture copy row to be a multiple of 256 bytes, and the
#: atlas is single channel, so its width is rounded up to that.
ROW_ALIGN = 256
#: Default place to look for a prebuilt atlas. Never committed: it is generated
#: content, and the repository stays pure text.
DEFAULT_ATLAS_PATH = os.path.join("cache", "debug_font_atlas.png")


def printable(text: str) -> str:
    """Return ``text`` limited to the glyphs the atlas carries.

    Anything outside ``32..126`` becomes a space rather than a question mark, so
    a stray non ASCII label degrades to blanks instead of drawing wrong glyphs.
    """
    out = []
    for ch in str(text):
        code = ord(ch)
        out.append(ch if FONT_FIRST <= code <= FONT_LAST else " ")
    return "".join(out)


def glyph_index(ch: str) -> int:
    """Atlas cell of one character, clamped into range.

    ``-1`` is not used for the space because a blank cell is already empty: the
    caller draws nothing when the returned cell has no coverage.
    """
    code = ord(str(ch)[:1] or " ")
    if code < FONT_FIRST:
        return 0
    return min(GLYPH_COUNT - 1, code - FONT_FIRST)


def glyph_char(index: int) -> str:
    """Character stored in atlas cell ``index``."""
    return chr(FONT_FIRST + int(max(0, min(GLYPH_COUNT - 1, index))))


def _load_font(pixel_height: int) -> Tuple[Any, Dict[str, Any]]:
    """Pillow font for the requested height, plus the metrics actually used.

    ``ImageFont.load_default(size=...)`` is the size aware form (Pillow 10.1+);
    older releases only have the fixed bitmap font, so the fallback draws that
    one glyph per call and scales it, which keeps the cell grid valid.
    """
    from PIL import ImageFont

    note = "load_default(size)"
    font = None
    try:
        font = ImageFont.load_default(size=int(pixel_height))
    except TypeError:
        font = ImageFont.load_default()
        note = "load_default scaled"
    ascent = int(pixel_height)
    descent = 0
    try:
        ascent, descent = font.getmetrics()
    except Exception:  # pragma: no cover - very old Pillow
        pass
    metrics = {
        "pixel_height": int(pixel_height),
        "ascent": int(ascent),
        "descent": int(descent),
        "source": note,
    }
    return font, metrics


def measure(font: Any) -> Tuple[int, int]:
    """Monospace cell size that fits every glyph the atlas carries.

    The widest advance decides the cell width, and the union of the bounding
    boxes decides the height, so a descender such as ``g`` cannot be clipped.
    """
    widest = 1
    top = 0
    bottom = 0
    for code in range(FONT_FIRST, FONT_LAST + 1):
        box = font.getbbox(chr(code))
        left, upper, right, lower = (box or (0, 0, 1, 1))[:4]
        widest = max(widest, int(right - left), int(right))
        top = min(top, int(upper))
        bottom = max(bottom, int(lower))
    cell_w = max(1, widest + CELL_PAD)
    cell_h = max(1, bottom - top + CELL_PAD)
    return cell_w, cell_h


def atlas_bytes(
    pixel_height: int = TARGET_PIXEL_HEIGHT,
) -> Tuple[int, int, int, bytes, Dict[str, Any]]:
    """Render the atlas. Returns ``(width, height, cell_width, data, info)``.

    ``data`` is ``width * height`` bytes of single channel coverage, row major,
    rows padded so the width is a multiple of ``ROW_ALIGN``.
    """
    from PIL import Image, ImageDraw

    font, info = _load_font(pixel_height)
    cell_w, cell_h = measure(font)
    used = cell_w * GLYPH_COUNT
    width = ((used + ROW_ALIGN - 1) // ROW_ALIGN) * ROW_ALIGN
    height = cell_h
    image = Image.new("L", (width, height), 0)
    draw = ImageDraw.Draw(image)
    for index in range(GLYPH_COUNT):
        draw.text((index * cell_w + 1, 0), glyph_char(index), fill=255, font=font)
    info.update(
        {
            "cell_width": int(cell_w),
            "cell_height": int(cell_h),
            "glyph_count": int(GLYPH_COUNT),
            "first": int(FONT_FIRST),
            "last": int(FONT_LAST),
            "width": int(width),
            "height": int(height),
            "used_width": int(used),
            "format": "r8unorm",
        }
    )
    return width, height, cell_w, image.tobytes(), info


def load_or_build(
    path: Optional[str] = None,
    pixel_height: int = TARGET_PIXEL_HEIGHT,
    save_when_missing: bool = True,
) -> Tuple[int, int, int, bytes, Dict[str, Any]]:
    """Return the atlas, preferring the file at ``path``.

    A file is only accepted when its geometry matches a freshly generated atlas
    of the requested height, so a stale cache entry can never shift the cell
    grid. On any mismatch or missing file the atlas is generated in memory, and
    when the directory is writable it is written back so the next process can
    load it. The return value is identical either way.
    """
    target = path if path is not None else DEFAULT_ATLAS_PATH
    built = atlas_bytes(pixel_height)
    width, height, cell_w, data, info = built
    info = dict(info)
    info["loaded_from"] = "generated"
    try:
        from PIL import Image

        if target and os.path.isfile(target):
            with Image.open(target) as image:
                gray = image.convert("L")
                if gray.size == (width, height):
                    loaded = gray.tobytes()
                    if loaded == data:
                        info["loaded_from"] = "file"
                        info["path"] = target
                        return width, height, cell_w, loaded, info
                    # Same size, different pixels: a different Pillow build.
                    # Regenerate rather than draw the wrong glyphs.
    except Exception as exc:  # pragma: no cover - unreadable cache
        info["load_error"] = "%s" % exc.__class__.__name__
    if save_when_missing and target:
        try:
            directory = os.path.dirname(os.path.abspath(target))
            if directory:
                os.makedirs(directory, exist_ok=True)
            from PIL import Image

            Image.frombytes("L", (width, height), data).save(target)
            info["path"] = target
        except Exception as exc:  # pragma: no cover - read only checkout
            info["save_error"] = "%s" % exc.__class__.__name__
    return width, height, cell_w, data, info


def text_cells(text: str) -> List[int]:
    """Atlas cell index of every character of ``text``, spaces included."""
    return [glyph_index(ch) for ch in printable(text)]


def text_size(
    text: str, cell_w: int, cell_h: Optional[int] = None
) -> Tuple[int, int]:
    """Pixel extent of ``text`` laid out with ``cell_w`` per character."""
    rows = str(text).split("\n")
    width = max(1, max(len(row) for row in rows)) * int(cell_w)
    height = len(rows) * int(cell_h if cell_h is not None else cell_w)
    return width, height


def layout(
    text: str, cell_w: int, line_height: Optional[int] = None
) -> List[Tuple[int, int, int]]:
    """Return ``(glyph_cell, x_offset, y_offset)`` per drawable character.

    ``\n`` starts a new row and is laid out before the character filter, so a
    multi line label works even though a newline is not itself a glyph. A space
    and anything outside the covered range produce no entry, so the caller only
    uploads quads that can put a pixel on screen. The offsets are relative to the
    top left of the label box.
    """
    step = int(line_height if line_height is not None else cell_w)
    out: List[Tuple[int, int, int]] = []
    for row, line in enumerate(str(text).split("\n")):
        x = 0
        for ch in printable(line):
            if ch != " ":
                out.append((glyph_index(ch), x, row * step))
            x += cell_w
    return out


def atlas_summary(pixel_height: int = TARGET_PIXEL_HEIGHT) -> Dict[str, Any]:
    """Small JSON friendly dict describing the atlas, for ``stats()`` and the CLI."""
    _width, _height, cell_w, _data, info = atlas_bytes(pixel_height)
    return info


def samples_with_coverage(
    data: bytes, width: int, height: int, cell_w: int,
    indices: Optional[Sequence[int]] = None,
) -> Dict[int, int]:
    """Non zero pixel count per atlas cell. Used by the tests to prove a glyph drew."""
    want = (
        range(GLYPH_COUNT)
        if indices is None
        else [int(i) for i in indices]
    )
    out: Dict[int, int] = {}
    for index in want:
        left = index * cell_w
        total = 0
        for row in range(height):
            base = row * width + left
            total += sum(1 for value in data[base: base + cell_w] if value)
        out[int(index)] = total
    return out
