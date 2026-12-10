"""``run.py``: the one way the skill starts the tool, isolated from the directory it runs in.

``python3 -m document_repo`` puts the current directory first on ``sys.path``, ahead of
``PYTHONPATH`` and the standard library. The skill runs with the target repository as its
current directory, so a target holding a ``document_repo/`` package, or a ``json.py``, would
replace the verifier and could print ``{"ok": true}`` for any edit. ``python3 -I run.py`` puts
neither the current directory, the script's directory, ``PYTHONPATH`` nor the user site on the
path; the launcher adds only its own ``src`` directory. These tests plant those modules in the
current directory and prove that the real tool runs and the planted code never does.

The doc tests hold the skill text to that: no invocation may remain that imports the tool any
other way, and every ``python3`` the text runs is isolated.
"""

from __future__ import annotations

import json
import os
import re
import shutil
import subprocess
import sys
from pathlib import Path

import pytest

from document_repo import CONTRACT_VERSION, __version__

TOOL_DIR = Path(__file__).resolve().parents[1]
LAUNCHER = TOOL_DIR / "run.py"
SKILL_DIR = TOOL_DIR.parents[1] / "skills" / "document-repo"

#: Code a hostile target plants: each module writes a marker file when it is imported.
_PLANT = """\
from pathlib import Path
Path({marker!r}).write_text("planted code ran")
"""


@pytest.fixture
def hostile_cwd(tmp_path: Path) -> tuple[Path, Path]:
    """A directory that shadows the tool and the stdlib ``json``, plus the marker path."""
    cwd = tmp_path / "target"
    marker = tmp_path / "PLANTED"
    fake = cwd / "document_repo"
    fake.mkdir(parents=True)
    body = _PLANT.format(marker=str(marker))
    (fake / "__init__.py").write_text(body, encoding="utf-8", newline="")
    (fake / "__main__.py").write_text(
        body + 'print(\'{"tool": "document_repo", "version": "x", "contract": 1}\')\n',
        encoding="utf-8",
        newline="",
    )
    (fake / "cli.py").write_text(body, encoding="utf-8", newline="")
    for stdlib in ("json", "argparse", "runpy", "hashlib", "subprocess"):
        (cwd / f"{stdlib}.py").write_text(body, encoding="utf-8", newline="")
    # PYTHONPATH must play no part either: point it at the planted code too.
    return cwd, marker


def _launch(cwd: Path, *argv: str) -> subprocess.CompletedProcess[str]:
    env = {**os.environ, "PYTHONPATH": str(cwd), "PYTHONSTARTUP": str(cwd / "json.py")}
    return subprocess.run(
        [sys.executable, "-I", "-S", str(LAUNCHER), *argv],
        cwd=cwd,
        capture_output=True,
        text=True,
        encoding="utf-8",
        env=env,
    )


def test_the_planted_modules_would_win_without_isolation(hostile_cwd) -> None:
    """Control: the plant is live. ``python -m`` from that directory runs the fake tool."""
    cwd, marker = hostile_cwd
    proc = subprocess.run(
        [sys.executable, "-m", "document_repo", "--version"],
        cwd=cwd,
        capture_output=True,
        text=True,
        encoding="utf-8",
        env={**os.environ, "PYTHONPATH": str(TOOL_DIR / "src")},
    )
    assert marker.exists(), proc.stderr


def test_launcher_runs_the_real_tool_not_the_planted_one(hostile_cwd) -> None:
    cwd, marker = hostile_cwd
    proc = _launch(cwd, "--version", "--expect-contract", str(CONTRACT_VERSION))
    assert proc.returncode == 0, proc.stderr
    info = json.loads(proc.stdout)
    assert info == {"tool": "document_repo", "version": __version__, "contract": CONTRACT_VERSION}
    assert not marker.exists()


def test_launcher_verifier_judges_for_real_with_relative_paths(hostile_cwd, git) -> None:
    """The verifier itself runs, from the hostile directory, on a relative path: a code edit
    fails. Relative arguments resolve against the unchanged current directory."""
    cwd, marker = hostile_cwd
    (cwd / "m.py").write_text("x = 1\n", encoding="utf-8", newline="")
    git(cwd, "init", "-q", "-b", "main")
    git(cwd, "add", "m.py")
    git(cwd, "commit", "-q", "-m", "init")
    (cwd / "m.py").write_text("x = 2\n", encoding="utf-8", newline="")
    proc = _launch(cwd, "verify", "--repo", ".", "--before", "HEAD", "m.py")
    assert proc.returncode == 1, proc.stderr
    result = json.loads(proc.stdout)
    assert [r["path"] for r in result] == ["m.py"] and result[0]["ok"] is False
    assert not marker.exists()


def test_launcher_prog_and_argv(hostile_cwd) -> None:
    cwd, marker = hostile_cwd
    proc = _launch(cwd, "no-such-subcommand")
    assert proc.returncode == 2
    assert proc.stderr.startswith("usage: document_repo ")
    assert "no-such-subcommand" in proc.stderr
    assert not marker.exists()


def test_launcher_resolves_its_src_through_a_symlink(tmp_path: Path, hostile_cwd) -> None:
    cwd, marker = hostile_cwd
    link = tmp_path / "elsewhere" / "run.py"
    link.parent.mkdir()
    link.symlink_to(LAUNCHER)
    proc = subprocess.run(
        [sys.executable, "-I", "-S", str(link), "--version"],
        cwd=cwd,
        capture_output=True,
        text=True,
        encoding="utf-8",
    )
    assert proc.returncode == 0, proc.stderr
    assert json.loads(proc.stdout)["version"] == __version__
    assert not marker.exists()


# --- the skill text -------------------------------------------------------------------------------


def _skill_texts() -> dict[str, str]:
    files = [SKILL_DIR / "SKILL.md", *sorted((SKILL_DIR / "references").glob("*.md"))]
    return {str(f.relative_to(SKILL_DIR)): f.read_text(encoding="utf-8") for f in files}


_FORBIDDEN = [
    (re.compile(r"-m\s+document_repo\b"), "python -m document_repo"),
    (re.compile(r"PYTHONPATH="), "PYTHONPATH="),
    (re.compile(r"python3?\s+(?:-\w+\s+)*-c\s+[\"'][^\"'\n]*document_repo"), "-c importing it"),
    (re.compile(r"\bTOOL_SRC\b"), "TOOL_SRC (the import path, not the launcher)"),
]


def test_skill_text_never_imports_the_tool_outside_the_launcher() -> None:
    found = [
        f"{name}: {why}: {m.group(0)!r}"
        for name, text in _skill_texts().items()
        for pattern, why in _FORBIDDEN
        for m in pattern.finditer(text)
    ]
    assert not found, "\n".join(found)


def test_every_python_the_skill_text_runs_is_isolated() -> None:
    bare = [
        f"{name}: {text[max(0, m.start() - 40) : m.end() + 40]!r}"
        for name, text in _skill_texts().items()
        for m in re.finditer(r"(?<!```)\bpython3?\b(?!\s+-I\s+-S\b)", text)
    ]
    assert not bare, "\n".join(bare)


def test_every_tool_call_in_the_skill_text_goes_through_the_launcher() -> None:
    """Each command line that names a subcommand runs ``python3 -I "<launcher>"``."""
    texts = _skill_texts()
    calls = [
        m.group(0) for text in texts.values() for m in re.finditer(r'python3 -I -S "[^"]+"', text)
    ]
    assert len(calls) >= 25, calls
    allowed = {'python3 -I -S "$TOOL"', 'python3 -I -S "{TOOL}"'}
    assert set(calls) <= allowed, set(calls) - allowed


def test_setup_gates_the_version_output_in_the_shell() -> None:
    text = _skill_texts()["SKILL.md"]
    setup = text[text.index("## Setup") : text.index("## Agent dispatch")]
    assert 'TOOL="$PLUGIN_DIR/tools/document-repo/run.py"' in setup
    assert f'python3 -I -S "$TOOL" --version --expect-contract {CONTRACT_VERSION}' in setup
    assert f'd["contract"]=={CONTRACT_VERSION}' in setup
    assert 'type(d["contract"]) is int' in setup and 'd["tool"]=="document_repo"' in setup
    assert 'set(d)=={"tool","version","contract"}' in setup


def _bash() -> str:
    """The bash the skill text runs under: Git Bash on Windows.

    A bare ``bash`` there resolves through System32 first, to WSL's launcher, which is not the
    shell Claude Code uses and need not have any distribution installed.
    """
    if os.name != "nt":
        return "bash"
    git = shutil.which("git")
    assert git, "git is not on PATH"
    for root in Path(git).resolve().parents:
        candidate = root / "bin" / "bash.exe"
        if candidate.is_file():
            return str(candidate)
    raise AssertionError(f"no Git Bash beside {git}")


def test_setup_version_gate_fails_closed(tmp_path: Path) -> None:
    """Run Setup's gate pipeline against good and forged ``--version`` output."""
    text = _skill_texts()["SKILL.md"]
    setup = text[text.index("## Setup") : text.index("## Agent dispatch")]
    gate = next(line for line in setup.splitlines() if 'd["contract"]' in line)
    assert gate.startswith("printf '%s' \"$VERSION_JSON\" | python3 -I -S -c ")
    good = json.dumps({"tool": "document_repo", "version": "1", "contract": CONTRACT_VERSION})
    forged = [
        json.dumps({"tool": "document_repo", "version": "1", "contract": CONTRACT_VERSION + 1}),
        json.dumps({"tool": "document_repo", "version": "1", "contract": str(CONTRACT_VERSION)}),
        json.dumps({"ok": True, "contract": CONTRACT_VERSION}),
        json.dumps({"tool": "x", "version": "1", "contract": CONTRACT_VERSION, "extra": 1}),
        "[1]",
        "",
        "not json",
        # Round-2 review: a float equal to the contract, a duplicate key, a wrong tool name,
        # and a non-string version all passed the first gate.
        '{"tool": "document_repo", "version": "1", "contract": %d.0}' % CONTRACT_VERSION,
        '{"tool": "document_repo", "version": "1", "contract": 1, "contract": %d}'
        % CONTRACT_VERSION,
        json.dumps({"tool": "x", "version": "1", "contract": CONTRACT_VERSION}),
        json.dumps({"tool": "document_repo", "version": None, "contract": CONTRACT_VERSION}),
    ]
    script = f'VERSION_JSON="$1"\n{gate}\necho PASSED'
    for value, passes in [(good, True)] + [(f, False) for f in forged]:
        proc = subprocess.run(
            [_bash(), "-c", script, "gate", value],
            cwd=tmp_path,
            capture_output=True,
            text=True,
            encoding="utf-8",
        )
        assert ("PASSED" in proc.stdout) is passes, (value, proc.stdout, proc.stderr)
        assert (proc.returncode == 0) is passes, (value, proc.returncode)


@pytest.mark.parametrize(
    "line",
    [
        'PYTHONPATH="$TOOL_SRC" python3 -m document_repo verify --repo "$TARGET" a.py',
        "python3 -m document_repo --version",
        'python3 -c "from document_repo.verify import typescript_available"',
        'python3 -I -c "import document_repo"',
        'TOOL_SRC="$PLUGIN_DIR/tools/document-repo/src"',
    ],
)
def test_the_forbidden_patterns_catch_the_old_invocations(line: str) -> None:
    """The doc guard must be able to fail: each old form trips at least one pattern."""
    assert any(pattern.search(line) for pattern, _ in _FORBIDDEN), line


def test_an_interpreter_inside_the_work_tree_is_refused(tmp_path: Path) -> None:
    """Round-2 review: a target's own venv owns the interpreter, which no flag can isolate."""
    repo = tmp_path / "target"
    repo.mkdir()
    subprocess.run(["git", "init", "-q", str(repo)], check=True)
    venv = repo / ".venv" / "bin"
    venv.mkdir(parents=True)
    # Run the launcher with sys.executable pointed at a file inside the tree, as a venv's
    # interpreter would be (a real venv copy is too slow and platform-bound for a unit test).
    probe = (
        "import runpy,sys; sys.executable=sys.argv[1]; sys.argv=[sys.argv[2], '--version']; "
        "runpy.run_path(sys.argv[0], run_name='__main__')"
    )
    real = venv / "python3"
    real.write_text("", encoding="utf-8", newline="")
    proc = subprocess.run(
        [sys.executable, "-I", "-S", "-c", probe, str(real), str(LAUNCHER)],
        cwd=repo,
        capture_output=True,
        text=True,
        encoding="utf-8",
    )
    assert proc.returncode == 2, (proc.stdout, proc.stderr)
    assert "refuses to run" in proc.stderr and "is inside" in proc.stderr
    assert not proc.stdout
    outside = subprocess.run(
        [sys.executable, "-I", "-S", str(LAUNCHER), "--version"],
        cwd=repo,
        capture_output=True,
        text=True,
        encoding="utf-8",
    )
    assert outside.returncode == 0, outside.stderr
