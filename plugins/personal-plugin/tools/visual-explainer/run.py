"""Start a bundled tool isolated from the directory it runs in: ``python3 -I -S run.py <args>``.

Every bundled tool has a byte-identical copy of this launcher. The copies differ only in the
per-tool constants block below: ``PACKAGE`` names the package under ``src/``; ``NEEDS_SITE`` says
whether the tool needs third-party packages from site-packages; ``REQUIRES`` and ``OPTIONAL`` name
the modules those packages provide. A repository test holds the copies equal (ADR-0013).

``python3 -m <package>``, ``python3 -c`` and ``python3 -`` put the current directory first on
``sys.path``, ahead of ``PYTHONPATH`` and the standard library. A skill usually runs with the
user's or a target repository as its current directory, so a ``json.py`` or a package of the
tool's name there would run in place of the real code. Under ``-I`` neither the current
directory, this script's directory, ``PYTHONPATH`` nor the user site is on the path.

``-I`` alone still loads site-packages before this file runs, and a ``.pth`` file there runs code
first; when the interpreter is a repository's own virtual environment, the repository owns that
code. So the launcher must be started with ``-S`` as well, and it works in this order:

1. Python 3.10 or newer, else exit 2.
2. Refuse (exit 2) unless both ``-I`` and ``-S`` are in effect.
3. Refuse (exit 2) an interpreter that belongs to the directory tree being worked on. Inside a
   repository (the nearest ancestor of the current directory with a ``.git`` entry) every
   candidate counts: the executable as given and resolved, its directory, the virtual
   environment ``site`` would read (a ``pyvenv.cfg`` beside the executable or one level up, and
   ``__PYVENV_LAUNCHER__`` on macOS) and the four ``sys`` prefixes. Outside any repository only
   a virtual environment under the current directory counts (an unpacked archive that ships one:
   the ``pyvenv.cfg`` folder, or a prefix that differs from the base prefix), so a base install
   under the home folder still runs when the current directory is ``~`` or ``/``. "Under" is
   decided by file identity (``os.path.samestat`` over each candidate's ancestors), so symlinks
   and a case-insensitive file system cannot dodge it.
   No ``git`` process runs, so ``PATH``, ``GIT_DIR``, ``safe.directory`` or a broken ``.git``
   cannot switch the check off. When the current directory cannot be resolved, a tool that
   needs site-packages refuses (exit 2); a standard-library tool goes on, since it never loads
   site-packages.
4. Only then, when ``NEEDS_SITE`` is true, run ``site.main()``, so site-packages and their
   ``.pth`` files load only from an interpreter already shown to be outside the repository.
   ``-I`` keeps the user site off, so packages installed with ``pip install --user`` are not
   seen; install them into the interpreter's own site-packages instead.
5. ``run.py --check-deps`` (the only argument) stops here: it imports each module in
   ``REQUIRES`` and ``OPTIONAL``, prints ``{"required": {name: bool}, "optional": {name: bool}}``
   and exits 0 when every required module imports, 3 when one does not. Skills check
   dependencies this way, never with ``python -c "import x"``, which loads site-packages before
   any check. Otherwise put the tool's own ``src`` (found from the resolved ``__file__``, so a
   symlink to this file works) first on ``sys.path`` and run the package as ``__main__``. The
   current directory is left as it is, so relative arguments keep their meaning.
"""

import sys

# ---- per-tool constants: the only lines that differ between copies (ADR-0013) ----
PACKAGE = "visual_explainer"
NEEDS_SITE = True
REQUIRES = ("aiofiles", "anthropic", "dotenv", "google.genai", "httpx", "PIL", "pydantic", "rich")
OPTIONAL = ("bs4", "docx", "pypdf")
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

EXIT_REFUSED = 2
EXIT_MISSING_DEPS = 3


def _ancestors(path: str) -> "list[str]":
    out = [path]
    while True:
        parent = os.path.dirname(out[-1])
        if parent == out[-1]:
            return out
        out.append(parent)


def _root() -> "tuple[str, os.stat_result, bool]":
    """(path, stat, is_repository): the nearest ancestor of the current directory holding a
    ``.git`` entry, else the current directory itself. Raises OSError."""
    cwd = os.path.realpath(os.getcwd())
    for directory in _ancestors(cwd):
        if os.path.lexists(os.path.join(directory, ".git")):
            return directory, os.stat(directory), True
    return cwd, os.stat(cwd), False


def _interpreter_paths() -> "list[tuple[str, str]]":
    """Each place this interpreter loads code from, now or in ``site.main()``."""
    found = []
    executables = [sys.executable]
    if sys.platform == "darwin":  # site.venv() reads this instead of sys.executable on macOS
        executables.append(os.environ.get("__PYVENV_LAUNCHER__", ""))
    for exe in filter(None, executables):
        exe = os.path.abspath(exe)
        exe_dir = os.path.dirname(exe)
        found += [("executable", exe), ("executable", os.path.realpath(exe))]
        found.append(("executable directory", exe_dir))
        for cfg in (
            os.path.join(exe_dir, "pyvenv.cfg"),
            os.path.join(os.path.dirname(exe_dir), "pyvenv.cfg"),
        ):
            if os.path.isfile(cfg):
                found.append(("virtual environment", os.path.dirname(cfg)))
    for label in ("prefix", "exec_prefix", "base_prefix", "base_exec_prefix"):
        found.append((label.replace("_", " "), getattr(sys, label, "")))
    return [(label, value) for label, value in found if value]


def _venv_roots() -> "list[tuple[str, str]]":
    """Only the virtual environments among ``_interpreter_paths()``: the ``pyvenv.cfg`` folders
    ``site`` would read, and a prefix that differs from the base prefix."""
    roots = [
        (label, value) for label, value in _interpreter_paths() if label == "virtual environment"
    ]
    base = getattr(sys, "base_prefix", "")
    for label in ("prefix", "exec_prefix"):
        value = getattr(sys, label, "")
        if value and value != base:
            roots.append((label, value))
    return roots


def _under(path: str, root: os.stat_result) -> bool:
    for candidate in {*_ancestors(os.path.abspath(path)), *_ancestors(os.path.realpath(path))}:
        try:
            if os.path.samestat(os.stat(candidate), root):
                return True
        except OSError:
            continue
    return False


def _interpreter_problem() -> "str | None":
    """Why this interpreter must not run here, or None when it may."""
    try:
        root, root_stat, in_repository = _root()
    except OSError as exc:
        if NEEDS_SITE:
            return (
                f"the current directory cannot be resolved ({exc}), so the interpreter "
                "cannot be checked"
            )
        return None
    # In a repository, nothing the interpreter loads may come from it. Outside one (an unpacked
    # archive), only a virtual environment under the current directory is refused, so a base
    # install under the home folder still runs from ``~``.
    candidates = _interpreter_paths() if in_repository else _venv_roots()
    where = "the repository" if in_repository else "the current directory (no repository)"
    for label, value in candidates:
        if _under(value, root_stat):
            return f"the Python {label} {value} is inside {root}, {where}"
    return None


_problem = _interpreter_problem()
if _problem:
    sys.stderr.write(
        f"{PACKAGE} refuses to run: {_problem}. Deactivate that virtual environment, or "
        "run with a python3 that lives outside the repository\n"
    )
    sys.exit(EXIT_REFUSED)

if NEEDS_SITE:
    import site  # noqa: E402 - the standard library's: -I keeps the current directory off

    site.main()

if sys.argv[1:] == ["--check-deps"]:
    import importlib  # noqa: E402
    import json  # noqa: E402

    def _importable(name: str) -> bool:
        try:
            importlib.import_module(name)
        except Exception:
            return False
        return True

    report = {
        "required": {name: _importable(name) for name in REQUIRES},
        "optional": {name: _importable(name) for name in OPTIONAL},
    }
    sys.stdout.write(json.dumps(report, sort_keys=True) + "\n")
    sys.exit(0 if all(report["required"].values()) else EXIT_MISSING_DEPS)

sys.path.insert(0, os.path.join(os.path.dirname(os.path.realpath(__file__)), "src"))
runpy.run_module(PACKAGE, run_name="__main__", alter_sys=True)
