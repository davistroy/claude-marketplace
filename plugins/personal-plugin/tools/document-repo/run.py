"""Start document_repo isolated from the directory it runs in: ``python3 -I run.py <args>``.

``python3 -m document_repo`` puts the current directory first on ``sys.path``, ahead of
``PYTHONPATH`` and the standard library. The skill runs with the target repository as its current
directory, so a target holding a ``document_repo/`` package or a ``json.py`` would replace the
verifier and could print a pass for any edit. Under ``-I`` neither the current directory, this
script's directory, ``PYTHONPATH`` nor the user site is on the path. This launcher adds exactly
one directory, its own ``src`` (found from the resolved ``__file__``, so a symlink to it works),
and runs the package as ``__main__``. The current directory is left as it is, so relative
arguments keep their meaning.

Always run it with ``-I -S``. Without ``-I`` the current directory is back on the path before
this file runs. Without ``-S`` the interpreter's site-packages load first, so a ``.pth`` file in an
active virtual environment (often the target's own) runs code before this file does. The tool
needs only the standard library, so ``-S`` costs nothing.

An interpreter that lives inside the current git work tree (a target's ``.venv``) is refused: the
target would own the interpreter itself, which no flag can isolate. Python 3.10 or newer.
"""

import os
import runpy
import subprocess
import sys

if sys.version_info < (3, 10):  # pragma: no cover - the tool's floor
    sys.stderr.write("document_repo needs Python 3.10 or newer\n")
    sys.exit(2)


def _inside(path: str, root: str) -> bool:
    return path == root or path.startswith(root.rstrip(os.sep) + os.sep)


def _interpreter_problem() -> "str | None":
    """Why this interpreter belongs to the current git work tree, or None when it does not."""
    try:
        proc = subprocess.run(
            ["git", "rev-parse", "--show-toplevel"], capture_output=True, text=True, check=False
        )
    except OSError:
        return None
    top = proc.stdout.strip()
    if proc.returncode != 0 or not top:
        return None
    root = os.path.realpath(top)
    for label, value in (
        ("executable", sys.executable),
        ("prefix", sys.prefix),
        ("base prefix", sys.base_prefix),
    ):
        if value and _inside(os.path.realpath(value), root):
            return f"the Python {label} {value} is inside the git work tree {root}"
    return None


_problem = _interpreter_problem()
if _problem:
    sys.stderr.write(
        f"document_repo refuses to run: {_problem}. Deactivate that virtual environment, or "
        "run with a python3 that lives outside the repository\n"
    )
    sys.exit(2)

sys.path.insert(0, os.path.join(os.path.dirname(os.path.realpath(__file__)), "src"))
runpy.run_module("document_repo", run_name="__main__", alter_sys=True)
