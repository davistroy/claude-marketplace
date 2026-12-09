"""CLI entry: ``python3 -I -S <tool dir>/run.py <selftest|survey|probe|run> ...``.

Skills always start it through the isolated launcher ``run.py`` beside ``src``
(ADR-0013), never with ``python -m``: ``-m`` puts the current directory first on
the import path, and this tool runs next to an untrusted PDF.

Exit status: 0 success; 1 self-test failed or an unexpected error; 64 usage error.
Exit 2 comes only from the launcher (refusal or a missing interpreter flag).
"""

import sys

from patternlib.core import main

if __name__ == "__main__":  # pragma: no cover - exercised via subprocess
    sys.exit(main())
