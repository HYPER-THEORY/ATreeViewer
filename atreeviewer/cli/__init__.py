"""Interactive command interface package (owner dev4).

``protocol`` is pure stdlib and imported eagerly so the grammar and the reply
envelope are cheap to read. The controller pulls numpy, so it is resolved
lazily through module level ``__getattr__``: importing atreeviewer.cli stays
inexpensive for the GUI and for tooling that only needs the grammar.
"""

from __future__ import annotations

import importlib
from typing import Any

from atreeviewer.cli import protocol

__all__ = ["HeadlessController", "protocol", "main"]


def main(*args: Any, **kwargs: Any) -> int:
    return importlib.import_module("atreeviewer.cli.repl").main(*args, **kwargs)


def __getattr__(name: str) -> Any:
    if name == "HeadlessController":
        return importlib.import_module("atreeviewer.cli.controller").HeadlessController
    raise AttributeError("module %r has no attribute %r" % (__name__, name))
