"""Error types used by the core data layer.

``AtreeError`` is the base class so callers can catch one type for everything
this package raises. Message handling goes through :func:`single_line_ascii` so
the CLI reply envelope contract (one line, ASCII) cannot be broken by a file
path that contains a newline or a non ASCII character.
"""

from __future__ import annotations


def single_line_ascii(message):
    # type: (object) -> str
    """Collapse ``message`` into one printable ASCII line.

    Newlines, tabs and carriage returns become single spaces, characters below
    0x20 or above 0x7E are dropped, and runs of spaces are squeezed. The result
    is safe to embed in a one line JSON envelope.
    """
    text = str(message)
    out = []
    for ch in text:
        code = ord(ch)
        if ch in "\r\n\t":
            out.append(" ")
        elif 0x20 <= code <= 0x7E:
            out.append(ch)
    return " ".join("".join(out).split())


class AtreeError(Exception):
    """Base class for every error raised by atreeviewer."""

    def __init__(self, message):
        # type: (object) -> None
        clean = single_line_ascii(message)
        super(AtreeError, self).__init__(clean)
        self.message = clean


class AtreeFormatError(AtreeError):
    """The bytes being read are not a supported .atree container."""


class AtreeIoError(AtreeError):
    """A file or a required runtime dependency could not be obtained."""
