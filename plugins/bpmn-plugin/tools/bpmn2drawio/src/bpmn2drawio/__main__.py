"""Package entry point, run by the isolated launcher: ``python -I -S <tool dir>/run.py``.

``python -m bpmn2drawio`` works too, but skills never use it: ``-m`` puts the current
directory first on the import path (ADR-0013).
"""

from .cli import main

if __name__ == "__main__":
    main()
