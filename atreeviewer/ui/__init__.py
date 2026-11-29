"""Qt widgets for ATreeViewer (owner: dev3).

Importing this package must stay cheap: the individual widget modules pull in
PySide6 themselves, and nothing here imports ``atreeviewer.core``,
``atreeviewer.render`` or ``atreeviewer.cli`` at module scope, per CONTRACT.md
section 8.
"""

from __future__ import annotations

__all__ = ["theme"]
