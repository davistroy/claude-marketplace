"""Package entry point, run by the isolated launcher `python3 -I -S <tool dir>/run.py`."""

from __future__ import annotations

import sys

from .cli import main

if __name__ == "__main__":  # pragma: no cover - exercised via subprocess
    sys.exit(main())
