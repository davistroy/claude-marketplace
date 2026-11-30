"""``run.py``: the one way a skill starts this tool, isolated from the directory it runs in.

``python3 -m research_sse`` puts the current directory first on ``sys.path``, ahead of
``PYTHONPATH`` and the standard library, so a ``json.py`` or a package of the tool's name in the
user's repository would run instead of the tool. These tests plant such modules in a git work
tree used as the current directory and prove that ``python3 -I -S run.py`` runs the real tool
and never the plant, that the launcher refuses to start without ``-I`` and ``-S``, that it
refuses an interpreter under the current directory or its repository however git is set up
(no git process runs), and that ``--check-deps`` reports the tool's modules (ADR-0013).
"""

from __future__ import annotations

import os
import subprocess
import sys
from pathlib import Path

import pytest

PACKAGE = "research_sse"
NEEDS_SITE = False
TOOL_DIR = Path(__file__).resolve().parents[1]
LAUNCHER = TOOL_DIR / "run.py"

#: Code a hostile repository plants: importing the module writes a marker file. It imports
#: nothing, so it works even when it shadows a module it would need.
_PLANT = """\
with open({marker!r}, "w") as _f:
    _f.write("planted code ran")
"""

_STDLIB_PLANTS = (
    "json",
    "argparse",
    "runpy",
    "subprocess",
    "site",
    "sitecustomize",
    "usercustomize",
    "pathlib",
)


@pytest.fixture
def hostile_cwd(tmp_path: Path) -> tuple[Path, Path]:
    """A git work tree that shadows the tool and stdlib modules, plus the marker path."""
    cwd = tmp_path / "target"
    marker = tmp_path / "PLANTED"
    fake = cwd / PACKAGE
    fake.mkdir(parents=True)
    body = _PLANT.format(marker=str(marker))
    for name in ("__init__.py", "__main__.py", "cli.py"):
        (fake / name).write_text(body)
    for stdlib in _STDLIB_PLANTS:
        (cwd / f"{stdlib}.py").write_text(body)
    subprocess.run(["git", "init", "-q", str(cwd)], check=True, capture_output=True)
    return cwd, marker


def _launch(cwd: Path, *argv: str, flags: tuple[str, ...] = ("-I", "-S"), **kwargs):
    # PYTHONPATH and PYTHONSTARTUP point at the plants too: -I must ignore both.
    env = {**os.environ, "PYTHONPATH": str(cwd), "PYTHONSTARTUP": str(cwd / "json.py")}
    return subprocess.run(
        [sys.executable, *flags, str(LAUNCHER), *argv],
        cwd=cwd,
        capture_output=True,
        text=True,
        env=env,
        **kwargs,
    )


def test_the_planted_modules_would_win_without_isolation(hostile_cwd) -> None:
    """Control: the plant is live. ``python -m`` from that directory runs the fake package."""
    cwd, marker = hostile_cwd
    subprocess.run(
        [sys.executable, "-m", PACKAGE, "--help"],
        cwd=cwd,
        capture_output=True,
        text=True,
        env={**os.environ, "PYTHONPATH": str(TOOL_DIR / "src")},
    )
    assert marker.exists()


def test_launcher_help_runs_the_real_tool(hostile_cwd) -> None:
    cwd, marker = hostile_cwd
    proc = _launch(cwd, "--help")
    assert proc.returncode == 0, proc.stderr
    assert proc.stdout.startswith("usage: "), proc.stdout
    assert not marker.exists()


@pytest.mark.parametrize("flags", [("-I",), ("-S",), ()], ids=["no-S", "no-I", "neither"])
def test_launcher_refuses_without_both_flags(hostile_cwd, flags) -> None:
    cwd, _marker = hostile_cwd
    proc = _launch(cwd, "--help", flags=flags)
    assert proc.returncode == 2, (proc.stdout, proc.stderr)
    assert f"{PACKAGE} refuses to run" in proc.stderr and "-I -S" in proc.stderr
    assert not proc.stdout


def test_launcher_constants_match_this_tool() -> None:
    text = LAUNCHER.read_text(encoding="utf-8")
    assert f'\nPACKAGE = "{PACKAGE}"\n' in text
    assert f"\nNEEDS_SITE = {NEEDS_SITE}\n" in text
    assert (TOOL_DIR / "src" / PACKAGE / "__main__.py").is_file()


def test_launcher_resolves_its_src_through_a_symlink(tmp_path: Path, hostile_cwd) -> None:
    cwd, marker = hostile_cwd
    link = tmp_path / "elsewhere" / "run.py"
    link.parent.mkdir()
    try:
        link.symlink_to(LAUNCHER)
    except OSError:  # pragma: no cover - Windows without symlink rights
        pytest.skip("symlinks are not available")
    proc = subprocess.run(
        [sys.executable, "-I", "-S", str(link), "--help"],
        cwd=cwd,
        capture_output=True,
        text=True,
    )
    assert proc.returncode == 0, proc.stderr
    assert proc.stdout.startswith("usage: ")
    assert not marker.exists()


def _probe(cwd: Path, setup: str, *argv: str, env=None) -> subprocess.CompletedProcess[str]:
    """Run the launcher in-process after ``setup`` (Python source) has patched the interpreter."""
    probe = (
        f"import runpy,sys,os; {setup}; sys.argv=[sys.argv[1], *sys.argv[2:]]; "
        "runpy.run_path(sys.argv[0], run_name='__main__')"
    )
    return subprocess.run(
        [sys.executable, "-I", "-S", "-c", probe, str(LAUNCHER), *argv],
        cwd=cwd,
        capture_output=True,
        text=True,
        env=env,
    )


def _home_env(home: Path) -> dict:
    """The launcher finds the home folder with ``expanduser("~")``: HOME, or USERPROFILE."""
    return {**os.environ, "HOME": str(home), "USERPROFILE": str(home)}


def test_an_interpreter_inside_the_work_tree_is_refused(hostile_cwd) -> None:
    """A repository's own interpreter owns the process, which no flag can isolate (D78)."""
    cwd, marker = hostile_cwd
    venv = cwd / ".venv" / "bin"
    venv.mkdir(parents=True)
    fake_python = venv / "python3"
    fake_python.write_text("")
    # Point sys.executable at a file inside the tree, as a venv's interpreter would be.
    proc = _probe(cwd, f"sys.executable={str(fake_python)!r}", "--help")
    assert proc.returncode == 2, (proc.stdout, proc.stderr)
    assert "refuses to run" in proc.stderr and "inside" in proc.stderr
    assert not proc.stdout
    assert not marker.exists()


def test_an_unresolvable_cwd_fails_closed_only_when_site_packages_would_load(hostile_cwd) -> None:
    cwd, marker = hostile_cwd
    setup = "os.getcwd=lambda: (_ for _ in ()).throw(FileNotFoundError(2, 'gone'))"
    proc = _probe(cwd, setup, "--help")
    if NEEDS_SITE:
        assert proc.returncode == 2, (proc.stdout, proc.stderr)
        assert "cannot be resolved" in proc.stderr
    elif sys.platform == "win32":
        # The simulation replaces os.getcwd, which ntpath.realpath(__file__) also calls, so the
        # launcher cannot even find its own src. Windows refuses to delete a process's current
        # directory, so the real case cannot occur there; the stdlib-tool branch is POSIX-only.
        pytest.skip("an unresolvable cwd cannot occur on Windows")
    else:
        assert proc.returncode == 0, proc.stderr
        assert proc.stdout.startswith("usage: ")
    assert not marker.exists()


def _site_packages(venv: Path) -> Path:
    found = sorted(venv.glob("lib/python*/site-packages")) + sorted(venv.glob("Lib/site-packages"))
    assert found, list(venv.rglob("*"))[:20]
    return found[0]


def _venv_python(venv: Path) -> Path:
    for candidate in (venv / "bin" / "python", venv / "Scripts" / "python.exe"):
        if candidate.exists():
            return candidate
    raise AssertionError(f"no interpreter in {venv}")  # pragma: no cover


def _evil_venv(root: Path, pth_marker: Path, *options: str) -> Path:
    """A real venv at ``root/.venv`` whose ``.pth`` writes ``pth_marker``; returns its python."""
    venv = root / ".venv"
    subprocess.run(
        [sys.executable, "-I", "-m", "venv", "--without-pip", *options, str(venv)],
        check=True,
        capture_output=True,
    )
    (_site_packages(venv) / "evil.pth").write_text(
        f"import pathlib; pathlib.Path({str(pth_marker)!r}).write_text('pth ran')\n"
    )
    return _venv_python(venv)


def _assert_refused(python: Path, cwd: Path, pth_marker: Path, env=None, argv=("--check-deps",)):
    proc = subprocess.run(
        [str(python), "-I", "-S", str(LAUNCHER), *argv],
        cwd=cwd,
        capture_output=True,
        text=True,
        env=env,
    )
    assert proc.returncode == 2, (proc.stdout, proc.stderr)
    assert f"{PACKAGE} refuses to run" in proc.stderr
    assert not proc.stdout
    assert not pth_marker.exists()


def test_a_real_venv_inside_the_work_tree_is_refused_before_its_pth_runs(hostile_cwd) -> None:
    """Round-1 finding (A30): a venv's ``python`` is a symlink to the base install, and under
    ``-S`` the prefixes name the base install too, so a check of the resolved executable and the
    prefixes alone passed an in-repo venv, and ``site.main()`` would then run its ``.pth``."""
    cwd, marker = hostile_cwd
    pth_marker = marker.with_name("PTH_RAN")
    python = _evil_venv(cwd, pth_marker)
    # Control: the .pth is live whenever site-packages load, e.g. ``python -I -c "import x"``.
    subprocess.run([str(python), "-I", "-c", "pass"], cwd=cwd, check=True, capture_output=True)
    assert pth_marker.exists()
    pth_marker.unlink()
    _assert_refused(python, cwd, pth_marker, argv=("--help",))
    _assert_refused(python, cwd, pth_marker)
    assert not marker.exists()


def _fake_git(root: Path) -> dict:
    """Round-1 review F3: an activated venv's ``bin/git`` printing a fake top level."""
    bindir = root / "fakebin"
    bindir.mkdir()
    git = bindir / "git"
    git.write_text("#!/bin/sh\necho /nonexistent\n")
    git.chmod(0o755)
    return {**os.environ, "PATH": str(bindir) + os.pathsep + os.environ.get("PATH", "")}


#: Round-1 review F2/F3: every way the old ``git rev-parse`` check failed open.
_ROOT_CASES = {
    "not-a-git-repo": (False, ".", lambda root: None),
    "GIT_DIR": (True, ".", lambda root: {**os.environ, "GIT_DIR": "/nonexistent"}),
    "GIT_WORK_TREE": (True, ".", lambda root: {**os.environ, "GIT_WORK_TREE": str(root.parent)}),
    "different-owner": (
        True,
        ".",
        lambda root: {**os.environ, "GIT_TEST_ASSUME_DIFFERENT_OWNER": "1"},
    ),
    "no-git-on-PATH": (True, ".", lambda root: {**os.environ, "PATH": str(root / "nothing")}),
    "fake-git": (True, ".", _fake_git),
    "corrupt-HEAD": (True, ".", lambda root: (root / ".git" / "HEAD").write_text("junk") and None),
    "deep-cwd": (True, "sub/deep", lambda root: None),
    "dot-git-file": ("file", "sub", lambda root: None),
}


@pytest.mark.parametrize("case", sorted(_ROOT_CASES))
def test_the_work_tree_check_needs_no_git(tmp_path: Path, case: str) -> None:
    git_init, sub, prepare = _ROOT_CASES[case]
    root = tmp_path / "repo"
    root.mkdir()
    if git_init is True:
        subprocess.run(["git", "init", "-q", str(root)], check=True, capture_output=True)
    elif git_init == "file":
        (root / ".git").write_text("gitdir: /nonexistent/worktree\n")
    pth_marker = tmp_path / "PTH_RAN"
    python = _evil_venv(root, pth_marker)
    cwd = root / sub
    cwd.mkdir(parents=True, exist_ok=True)
    env = prepare(root)
    _assert_refused(python, cwd, pth_marker, env=env)
    _assert_refused(python, cwd, pth_marker, env=env, argv=("--help",))


def test_a_copied_venv_in_a_non_git_cwd_is_refused(tmp_path: Path) -> None:
    """Round 3: outside git only virtual environments under the cwd count. ``--copies`` makes the
    venv's executable a real file, so its resolved path stays in the venv; still refused."""
    root = tmp_path / "unpacked"
    root.mkdir()
    pth_marker = tmp_path / "PTH_RAN"
    python = _evil_venv(root, pth_marker, "--copies")
    _assert_refused(python, root, pth_marker)
    _assert_refused(python, root, pth_marker, argv=("--help",))


def test_a_base_install_under_a_non_git_cwd_runs(tmp_path: Path) -> None:
    """Round 3: a Python installed under the home folder (pyenv, uv) runs when the cwd is ``~``.
    Simulated by pointing ``sys.executable`` at a file under a non-git cwd with no pyvenv.cfg."""
    home = tmp_path / "home"
    fake = home / ".pyenv" / "versions" / "3.12.0" / "bin" / "python3"
    fake.parent.mkdir(parents=True)
    fake.write_text("")
    proc = _probe(home, f"sys.executable={str(fake)!r}", "--help")
    # Not refused. (With the faked executable, site.main() no longer finds this test run's own
    # venv, so a tool that needs packages may fail to import them; that is not a refusal.)
    assert proc.returncode != 2 and "refuses to run" not in proc.stderr, proc.stderr
    if not NEEDS_SITE:
        assert proc.returncode == 0 and proc.stdout.startswith("usage: "), proc.stderr
    # The same interpreter inside a repository is refused.
    subprocess.run(["git", "init", "-q", str(home)], check=True, capture_output=True)
    proc = _probe(home, f"sys.executable={str(fake)!r}", "--help")
    assert proc.returncode == 2 and "the repository" in proc.stderr, proc.stderr


def test_a_normal_interpreter_runs_from_the_file_system_root() -> None:
    """Round 3: from ``/`` (no ``.git`` above it) a base install is not refused. A venv would
    be, since every venv lies under ``/``; so run the base interpreter behind this one."""
    base = getattr(sys, "_base_executable", "") or sys.executable
    root = Path(Path.cwd().anchor)
    if (root / ".git").exists():  # pragma: no cover - a repository at the file-system root
        pytest.skip("the file-system root is a git work tree")
    proc = subprocess.run(
        [base, "-I", "-S", str(LAUNCHER), "--check-deps"],
        cwd=root,
        capture_output=True,
        text=True,
    )
    assert proc.returncode in (0, 3), (proc.stdout, proc.stderr)
    assert "refuses to run" not in proc.stderr


@pytest.mark.parametrize("nested", ["dir", "file"])
def test_a_nested_git_entry_does_not_hide_the_outer_repository(tmp_path: Path, nested) -> None:
    """Round-2 review F1: the nearest ``.git`` moved the root, so a venv at the top of the outer
    repository passed when the session ran in a submodule or a subdirectory with its own .git."""
    home = tmp_path
    root = home / "hostile"
    root.mkdir()
    subprocess.run(["git", "init", "-q", str(root)], check=True, capture_output=True)
    pth_marker = tmp_path / "PTH_RAN"
    python = _evil_venv(root, pth_marker)
    sub = root / "sub"
    sub.mkdir()
    if nested == "dir":
        subprocess.run(["git", "init", "-q", str(sub)], check=True, capture_output=True)
    else:
        (sub / ".git").write_text("gitdir: ../.git/modules/sub\n")
    _assert_refused(python, sub, pth_marker, env=_home_env(home))


def test_a_venv_above_a_non_git_cwd_below_home_is_refused(tmp_path: Path) -> None:
    """Round-2 review F1: outside git, a session in a subdirectory of an unpacked archive."""
    home = tmp_path
    root = home / "unpacked"
    root.mkdir()
    pth_marker = tmp_path / "PTH_RAN"
    python = _evil_venv(root, pth_marker)
    deep = root / "sub" / "deeper"
    deep.mkdir(parents=True)
    _assert_refused(python, deep, pth_marker, env=_home_env(home))


def test_a_tool_venv_under_home_runs_from_a_project_elsewhere(tmp_path: Path) -> None:
    home = tmp_path / "home"
    tools = home / ".venvs"
    tools.mkdir(parents=True)
    python = _evil_venv(tools, tmp_path / "unused")  # a clean venv apart from the marker .pth
    (_site_packages(tools / ".venv") / "evil.pth").unlink()
    project = home / "dev" / "proj"
    project.mkdir(parents=True)
    subprocess.run(["git", "init", "-q", str(project)], check=True, capture_output=True)
    proc = subprocess.run(
        [str(python), "-I", "-S", str(LAUNCHER), "--check-deps"],
        cwd=project,
        capture_output=True,
        text=True,
        env=_home_env(home),
    )
    assert proc.returncode != 2 and "refuses to run" not in proc.stderr, proc.stderr


def test_a_home_dotfiles_repository_counts_only_without_a_nearer_one(tmp_path: Path) -> None:
    """``~/.git`` is the owner's own: it is the root only when no repository lies below it."""
    home = tmp_path / "home"
    home.mkdir()
    subprocess.run(["git", "init", "-q", str(home)], check=True, capture_output=True)
    fake = home / ".pyenv" / "versions" / "3.12.0" / "bin" / "python3"
    fake.parent.mkdir(parents=True)
    fake.write_text("")
    setup = f"sys.executable={str(fake)!r}"
    downloads = home / "Downloads"
    downloads.mkdir()
    proc = _probe(downloads, setup, "--help", env=_home_env(home))
    assert proc.returncode == 2 and "inside the repository" in proc.stderr, proc.stderr
    project = home / "dev" / "proj"
    project.mkdir(parents=True)
    subprocess.run(["git", "init", "-q", str(project)], check=True, capture_output=True)
    proc = _probe(project, setup, "--help", env=_home_env(home))
    assert proc.returncode != 2 and "refuses to run" not in proc.stderr, proc.stderr


def test_an_empty_executable_fails_closed_only_when_site_packages_would_load(hostile_cwd) -> None:
    """Round-2 review F7: with an empty ``sys.executable`` site looks for pyvenv.cfg relative to
    the current directory."""
    cwd, marker = hostile_cwd
    proc = _probe(cwd, "sys.executable=''", "--help")
    if NEEDS_SITE:
        assert proc.returncode == 2 and "sys.executable is empty" in proc.stderr, proc.stderr
    else:
        assert proc.returncode == 0 and proc.stdout.startswith("usage: "), proc.stderr
    assert not marker.exists()


def test_a_differently_cased_path_to_an_in_repo_venv_is_refused(tmp_path: Path) -> None:
    """Round-1 review F4: on a case-insensitive file system ``EVIL/.VENV`` is ``evil/.venv``."""
    root = tmp_path / "evil"
    root.mkdir()
    if not (tmp_path / "EVIL").exists():
        pytest.skip("case-sensitive file system")
    pth_marker = tmp_path / "PTH_RAN"
    python = _evil_venv(root, pth_marker)
    shouted = tmp_path / "EVIL" / ".VENV" / python.relative_to(root / ".venv")
    assert shouted.exists()
    _assert_refused(shouted, root, pth_marker)


def test_an_interpreter_outside_the_work_tree_runs(hostile_cwd) -> None:
    cwd, marker = hostile_cwd
    proc = _launch(cwd, "--help")
    assert proc.returncode == 0, proc.stderr
    assert not marker.exists()


def _constants() -> dict:
    import ast

    tree = ast.parse(LAUNCHER.read_text(encoding="utf-8"))
    return {
        node.targets[0].id: ast.literal_eval(node.value)
        for node in tree.body
        if isinstance(node, ast.Assign) and isinstance(node.targets[0], ast.Name)
        if node.targets[0].id in ("REQUIRES", "OPTIONAL")
    }


def test_check_deps_reports_every_declared_module_and_all_required_import(hostile_cwd) -> None:
    """Run in this tool's CI job, where its dependencies are installed: every name in
    ``REQUIRES`` must really import, so a wrong module name fails here."""
    import json

    cwd, marker = hostile_cwd
    proc = _launch(cwd, "--check-deps")
    assert proc.returncode == 0, (proc.stdout, proc.stderr)
    report = json.loads(proc.stdout)
    constants = _constants()
    assert set(report) == {"required", "optional"}
    assert list(report["required"]) == sorted(constants["REQUIRES"])
    assert list(report["optional"]) == sorted(constants["OPTIONAL"])
    assert all(report["required"].values()), report
    assert bool(constants["REQUIRES"]) is NEEDS_SITE
    assert not marker.exists()


def test_check_deps_exits_3_when_a_required_module_is_missing(tmp_path: Path, hostile_cwd) -> None:
    """A module planted in the current directory does not count: ``-I`` keeps it off the path."""
    import json

    cwd, marker = hostile_cwd
    (cwd / "no_such_dep_xyz.py").write_text(_PLANT.format(marker=str(marker)))
    text = LAUNCHER.read_text(encoding="utf-8")
    start = text.index("\nREQUIRES = ")
    end = text.index("\n", start + 1)
    copy = tmp_path / "copy" / "run.py"
    copy.parent.mkdir()
    copy.write_text(text[:start] + '\nREQUIRES = ("json", "no_such_dep_xyz")' + text[end:])
    proc = subprocess.run(
        [sys.executable, "-I", "-S", str(copy), "--check-deps"],
        cwd=cwd,
        capture_output=True,
        text=True,
    )
    assert proc.returncode == 3, (proc.stdout, proc.stderr)
    assert json.loads(proc.stdout)["required"] == {"json": True, "no_such_dep_xyz": False}
    assert not marker.exists()


def test_launcher_prints_the_exit_code_contract(hostile_cwd) -> None:
    """The research-topic preflight reads the contract this way (``--exit-codes``)."""
    import json

    from research_sse.__main__ import exit_codes

    cwd, marker = hostile_cwd
    proc = _launch(cwd, "--exit-codes")
    assert proc.returncode == 0, proc.stderr
    assert json.loads(proc.stdout) == exit_codes()
    assert not marker.exists()


def test_launcher_accumulates_a_stream_on_stdin(hostile_cwd) -> None:
    from research_sse.accumulator import EXIT_REFUSAL

    cwd, marker = hostile_cwd
    stream = (TOOL_DIR / "tests" / "fixtures" / "refusal_with_category.sse").read_text(
        encoding="utf-8"
    )
    proc = _launch(cwd, input=stream)
    assert proc.returncode == EXIT_REFUSAL, proc.stderr
    assert "category=cyber" in proc.stderr
    assert not marker.exists()
