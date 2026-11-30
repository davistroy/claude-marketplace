"""Start document_repo isolated from the directory it runs in: ``python3 -I run.py <args>``.

``python3 -m document_repo`` puts the current directory first on ``sys.path``, ahead of
``PYTHONPATH`` and the standard library. The skill runs with the target repository as its current
directory, so a target holding a ``document_repo/`` package or a ``json.py`` would replace the
verifier and could print a pass for any edit. Under ``-I`` neither the current directory, this
script's directory, ``PYTHONPATH`` nor the user site is on the path. This launcher adds exactly
one directory, its own ``src`` (found from the resolved ``__file__``, so a symlink to it works),
and runs the package as ``__main__``. The current directory is left as it is, so relative
arguments keep their meaning.

Always run it with ``-I``: without it the current directory is back on the path before this file
runs, and the isolation is gone. Python 3.10 or newer.
"""

import os
import runpy
import sys

if sys.version_info < (3, 10):  # pragma: no cover - the tool's floor
    sys.stderr.write("document_repo needs Python 3.10 or newer\n")
    sys.exit(2)

sys.path.insert(0, os.path.join(os.path.dirname(os.path.realpath(__file__)), "src"))
runpy.run_module("document_repo", run_name="__main__", alter_sys=True)
