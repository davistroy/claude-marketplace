"""Start a bundled tool isolated from the directory it runs in: ``python3 -I -S run.py <args>``.

Every bundled tool has a byte-identical copy of this launcher. The copies differ only in the
per-tool constants block below: ``PACKAGE`` names the package under ``src/``, and ``NEEDS_SITE``
says whether the tool needs third-party packages from site-packages. A repository test holds the
copies equal (ADR-0013).

``python3 -m <package>``, ``python3 -c`` and ``python3 -`` put the current directory first on
``sys.path``, ahead of ``PYTHONPATH`` and the standard library. A skill usually runs with the
user's or a target repository as its current directory, so a ``json.py`` or a package of the
tool's name there would run in place of the real code. Under ``-I`` neither the current
directory, this script's directory, ``PYTHONPATH`` nor the user site is on the path.

``-I`` alone still loads site-packages before this file runs, and a ``.pth`` file there runs code
first; when the interpreter is a target's own virtual environment, the target owns that code. So
the launcher must be started with ``-S`` as well, and it works in this order:

1. Python 3.10 or newer, else exit 2.
2. Refuse (exit 2) unless both ``-I`` and ``-S`` are in effect.
3. Refuse (exit 2) an interpreter that lives inside the current git work tree: its executable,
   its virtual environment, or its prefixes. The target would own the interpreter itself, which
   no flag can isolate.
4. Only then, when ``NEEDS_SITE`` is true, run ``site.main()``, so site-packages and their
   ``.pth`` files load only from an interpreter already shown to be outside the repository.
   ``-I`` keeps the user site off, so packages installed with ``pip install --user`` are not
   seen; install them into the interpreter's own site-packages instead. When ``NEEDS_SITE`` is
   false the tool needs only the standard library and site-packages never load.
5. Put the tool's own ``src`` (found from the resolved ``__file__``, so a symlink to this file
   works) first on ``sys.path`` and run the package as ``__main__``. The current directory is
   left as it is, so relative arguments keep their meaning.
"""

import sys

# ---- per-tool constants: the only lines that differ between copies (ADR-0013) ----
PACKAGE = "feedback_docx_generator"
NEEDS_SITE = True
# ---- end per-tool constants ----

if sys.version_info < (3, 10):  # noqa: UP036  # pragma: no cover - the tools' floor
    sys.stderr.write(f"{PACKAGE} needs Python 3.10 or newer\n")
    sys.exit(2)

if not (sys.flags.isolated and sys.flags.no_site):
    sys.stderr.write(
        f"{PACKAGE} refuses to run: start it as `python3 -I -S {sys.argv[0]} ...`. -I keeps "
        "the current directory, PYTHONPATH and the user site off the import path; -S stops "
        "site-packages (and their .pth files) loading before the interpreter is checked\n"
    )
    sys.exit(2)

import os  # noqa: E402 - imported only after the flags are proven
import runpy  # noqa: E402
import subprocess  # noqa: E402


def _inside(path: str, root: str) -> bool:
    path, root = os.path.normcase(path), os.path.normcase(root)
    return path == root or path.startswith(root.rstrip(os.sep) + os.sep)


def _interpreter_paths() -> "list[tuple[str, str]]":
    """Each place this interpreter loads code from, now or in ``site.main()``.

    ``site`` finds a virtual environment from the unresolved executable path (a ``pyvenv.cfg``
    beside it or one level up), and a venv's ``python`` is usually a symlink to a base install.
    Under ``-S`` the prefixes still name that base install. So the executable's own directory and
    the venv directory are checked as well as the resolved executable and the prefixes.
    """
    found = []
    executables = [sys.executable]
    if sys.platform == "darwin":  # site.venv() reads this instead of sys.executable on macOS
        executables.append(os.environ.get("__PYVENV_LAUNCHER__", ""))
    for exe in filter(None, executables):
        exe_dir = os.path.dirname(os.path.abspath(exe))
        found += [("executable", exe), ("executable directory", exe_dir)]
        venv = os.path.dirname(exe_dir)
        for cfg in (os.path.join(exe_dir, "pyvenv.cfg"), os.path.join(venv, "pyvenv.cfg")):
            if os.path.isfile(cfg):
                found.append(("virtual environment", os.path.dirname(cfg)))
    for label in ("prefix", "exec_prefix", "base_prefix", "base_exec_prefix"):
        found.append((label.replace("_", " "), getattr(sys, label, "")))
    return [(label, value) for label, value in found if value]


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
    for label, value in _interpreter_paths():
        if _inside(os.path.realpath(value), root):
            return f"the Python {label} {value} is inside the git work tree {root}"
    return None


_problem = _interpreter_problem()
if _problem:
    sys.stderr.write(
        f"{PACKAGE} refuses to run: {_problem}. Deactivate that virtual environment, or "
        "run with a python3 that lives outside the repository\n"
    )
    sys.exit(2)

if NEEDS_SITE:
    import site  # noqa: E402 - the standard library's: -I keeps the current directory off

    site.main()

sys.path.insert(0, os.path.join(os.path.dirname(os.path.realpath(__file__)), "src"))
runpy.run_module(PACKAGE, run_name="__main__", alter_sys=True)
