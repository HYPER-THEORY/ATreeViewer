"""Qt widgets for ATreeViewer (owner: dev3).

Importing this package must stay cheap: the individual widget modules pull in
PySide6 themselves, and nothing here imports ``atreeviewer.core``,
``atreeviewer.render`` or ``atreeviewer.cli`` at module scope, per CONTRACT.md
section 8.  That is also why the package re-exports nothing: an ``__all__`` of
submodule names would advertise a surface the package does not bind, and every
caller imports the module it wants -- ``from atreeviewer.ui import theme`` --
which works without anything here paying for it.
"""

from __future__ import annotations
