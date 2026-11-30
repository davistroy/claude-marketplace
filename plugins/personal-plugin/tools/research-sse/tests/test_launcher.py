"""``run.py``: the one way a skill starts this tool, isolated from the directory it runs in.

``python3 -m research_sse`` puts the current directory first on ``sys.path``, ahead of
``PYTHONPATH`` and the standard library, so a ``json.py`` or a package of the tool's name in the
user's repository would run instead of the tool. These tests plant such modules in a git work
tree used as the current directory and prove that ``python3 -I -S run.py`` runs the real tool
and never the plant, that the launcher refuses to start without ``-I`` and ``-S``, and that it
refuses an interpreter that lives inside the current work tree (ADR-0013).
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


def test_an_interpreter_inside_the_work_tree_is_refused(hostile_cwd) -> None:
    """A target's own interpreter owns the process, which no flag can isolate (D78)."""
    cwd, marker = hostile_cwd
    venv = cwd / ".venv" / "bin"
    venv.mkdir(parents=True)
    fake_python = venv / "python3"
    fake_python.write_text("")
    # Point sys.executable at a file inside the tree, as a venv's interpreter would be.
    probe = (
        "import runpy,sys; sys.executable=sys.argv[1]; sys.argv=[sys.argv[2], '--help']; "
        "runpy.run_path(sys.argv[0], run_name='__main__')"
    )
    proc = subprocess.run(
        [sys.executable, "-I", "-S", "-c", probe, str(fake_python), str(LAUNCHER)],
        cwd=cwd,
        capture_output=True,
        text=True,
    )
    assert proc.returncode == 2, (proc.stdout, proc.stderr)
    assert "inside the git work tree" in proc.stderr
    assert not proc.stdout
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


def test_a_real_venv_inside_the_work_tree_is_refused_before_its_pth_runs(hostile_cwd) -> None:
    """Round-1 finding (A30): a venv's ``python`` is a symlink to the base install, and under
    ``-S`` the prefixes name the base install too, so a check of the resolved executable and the
    prefixes alone passed an in-repo venv, and ``site.main()`` would then run its ``.pth``."""
    cwd, marker = hostile_cwd
    venv = cwd / ".venv"
    subprocess.run(
        [sys.executable, "-m", "venv", "--without-pip", str(venv)],
        check=True,
        capture_output=True,
    )
    pth_marker = marker.with_name("PTH_RAN")
    (_site_packages(venv) / "evil.pth").write_text(
        f"import pathlib; pathlib.Path({str(pth_marker)!r}).write_text('pth ran')\n"
    )
    python = _venv_python(venv)
    # Control: the .pth is live whenever site-packages load.
    subprocess.run([str(python), "-I", "-c", "pass"], cwd=cwd, check=True, capture_output=True)
    assert pth_marker.exists()
    pth_marker.unlink()

    proc = subprocess.run(
        [str(python), "-I", "-S", str(LAUNCHER), "--help"],
        cwd=cwd,
        capture_output=True,
        text=True,
    )
    assert proc.returncode == 2, (proc.stdout, proc.stderr)
    assert "inside the git work tree" in proc.stderr
    assert not pth_marker.exists()
    assert not marker.exists()


def test_an_interpreter_outside_the_work_tree_runs(hostile_cwd) -> None:
    cwd, marker = hostile_cwd
    proc = _launch(cwd, "--help")
    assert proc.returncode == 0, proc.stderr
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
