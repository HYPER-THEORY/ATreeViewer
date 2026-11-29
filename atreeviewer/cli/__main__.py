"""Entry point for ``python -m atreeviewer.cli``."""

from __future__ import annotations

import sys

from atreeviewer.cli.repl import main

if __name__ == "__main__":
    sys.exit(main())
