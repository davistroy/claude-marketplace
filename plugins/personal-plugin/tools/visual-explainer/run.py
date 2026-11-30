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
3. Refuse (exit 2) an interpreter that belongs to the directory tree being worked on. Two rules,
   both decided by file identity (``os.path.samestat`` over each candidate's ancestors, so
   symlinks and a case-insensitive file system cannot dodge them) and without running ``git``
   (so ``PATH``, ``GIT_DIR``, ``safe.directory`` or a broken ``.git`` cannot switch them off):

   a. Repository rule. Every ancestor of the current directory that holds a ``.git`` entry is
      a root; the walk stops below the home folder (when the current directory is under it) and
      goes to ``/`` otherwise. A nested ``.git`` (a submodule, a monorepo subdirectory) does not
      hide an outer repository. When no root is found below the home folder and the home folder
      itself holds ``.git``, the home folder is the root (the owner's own dotfiles repository; a
      repository cannot plant ``~/.git``). Nothing the interpreter loads may lie under a root:
      the executable as given and resolved, its directory, the virtual environment ``site``
      would read (a ``pyvenv.cfg`` beside the executable or one level up, and
      ``__PYVENV_LAUNCHER__`` on macOS) and the four ``sys`` prefixes.
   b. Virtual-environment rule. A virtual environment (the ``pyvenv.cfg`` folder, or a prefix
      that differs from the base prefix) may not lie under the current directory or under any
      of its ancestors strictly below the home folder: an unpacked archive that ships one, even
      when the session runs in a subdirectory. A base install under the current directory runs,
      so a pyenv or uv Python under ``~`` works from ``~`` or ``/``; a tool venv under ``~`` works
      from a project directory elsewhere.

   This is defence in depth, not a guarantee: an activated hostile venv can make ``bin/python``
   a script that runs its own code and then ``exec``s a clean Python, which no check inside
   Python can see. What the launcher guarantees is isolation from the current directory,
   ``PYTHONPATH`` and the user site. Standalone or conda installs outside git are not detected.
   When the current directory cannot be resolved, or ``sys.executable`` is empty (``site``
   would then look for ``pyvenv.cfg`` relative to the current directory), a tool that needs
   site-packages refuses; a standard-library tool goes on, since it never loads site-packages.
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


def _scopes() -> "tuple[list[tuple[str, os.stat_result]], list[tuple[str, os.stat_result]]]":
    """(repository roots, virtual-environment scopes), each as (path, stat). Raises OSError."""
    cwd = os.path.realpath(os.getcwd())
    chain = _ancestors(cwd)
    stats = [os.stat(d) for d in chain]
    try:
        home_stat = os.stat(os.path.realpath(os.path.expanduser("~")))
    except OSError:
        home_stat = None
    home_at = next(
        (i for i, st in enumerate(stats) if home_stat and os.path.samestat(st, home_stat)), None
    )
    below = range(len(chain)) if home_at is None else range(home_at)

    def has_git(i: int) -> bool:
        return os.path.lexists(os.path.join(chain[i], ".git"))

    repos = [i for i in below if has_git(i)]
    if not repos and home_at is not None and has_git(home_at):
        repos = [home_at]  # the owner's own dotfiles repository
    venv_scope = {0} if home_at is None else {0, *below}
    return (
        [(chain[i], stats[i]) for i in repos],
        [(chain[i], stats[i]) for i in sorted(venv_scope)],
    )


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


_ADVICE = (
    "; deactivate that virtual environment, or run with a python3 that lives outside this "
    "directory tree"
)


def _interpreter_problem() -> "str | None":
    """Why this interpreter must not run here, or None when it may."""
    if NEEDS_SITE and not sys.executable:
        return (
            "sys.executable is empty, so site would look for pyvenv.cfg relative to the current "
            "directory; run it with a python3 started by its path"
        )
    try:
        repos, venv_scope = _scopes()
    except OSError as exc:
        if NEEDS_SITE:
            return (
                f"the current directory cannot be resolved ({exc}), so the interpreter cannot "
                "be checked; run it from a directory that exists and can be read"
            )
        return None
    everything = _interpreter_paths()
    for root, root_stat in repos:
        for label, value in everything:
            if _under(value, root_stat):
                return f"the Python {label} {value} is inside the repository {root}{_ADVICE}"
    venvs = _venv_roots()
    for root, root_stat in venv_scope:
        for label, value in venvs:
            if _under(value, root_stat):
                return f"the Python {label} {value} is a virtual environment inside {root}{_ADVICE}"
    return None


_problem = _interpreter_problem()
if _problem:
    sys.stderr.write(f"{PACKAGE} refuses to run: {_problem}\n")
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
