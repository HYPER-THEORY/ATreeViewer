"""ATreeViewer package root.

Only the version string lives here on purpose: importing this package must not
pull in Qt, wgpu or the core parsers, so that tooling and tests can read
``atreeviewer.__version__`` and ``atreeviewer._deps`` cheaply.
"""

from __future__ import annotations

__version__ = "0.1.0"

__all__ = ["__version__"]
