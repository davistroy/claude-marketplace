import argparse
import io
import json
import os
import re
import subprocess
import sys
from pathlib import Path

import pytest

import document_repo.cli as cli
from document_repo import CONTRACT_VERSION, __version__, _plugin_version
from document_repo.cli import emit, load_json, main

TOOL_SRC = Path(__file__).resolve().parents[1] / "src"


PLUGIN_JSON = Path(__file__).resolve().parents[3] / ".claude-plugin" / "plugin.json"


def test_version_flag_prints_json(capsys: pytest.CaptureFixture[str]) -> None:
    assert main(["--version"]) == 0
    info = json.loads(capsys.readouterr().out)
    assert info == {"tool": "document_repo", "version": __version__, "contract": CONTRACT_VERSION}


def test_version_tracks_the_plugin_version() -> None:
    # Derived from the file, never a copy: a bump of plugin.json moves the tool's version too.
    assert __version__ == json.loads(PLUGIN_JSON.read_text())["version"]
    assert __version__ != "0.1.0"


@pytest.mark.parametrize("content", [None, "{broken", "[]", '{"version": ""}', '{"version": 3}'])
def test_plugin_version_is_unknown_when_unreadable(tmp_path: Path, content: str | None) -> None:
    path = tmp_path / "plugin.json"
    if content is not None:
        path.write_text(content)
    assert _plugin_version(path) == "unknown"


def test_expect_contract_matching_runs(capsys: pytest.CaptureFixture[str]) -> None:
    assert main(["--version", "--expect-contract", str(CONTRACT_VERSION)]) == 0
    assert json.loads(capsys.readouterr().out)["contract"] == CONTRACT_VERSION


@pytest.mark.parametrize("other", [CONTRACT_VERSION - 1, CONTRACT_VERSION + 1, 0])
def test_expect_contract_mismatch_exits_3_before_running_anything(
    tmp_path: Path, capsys: pytest.CaptureFixture[str], other: int
) -> None:
    out = tmp_path / "inv.json"
    argv = ["--expect-contract", str(other), "inventory", str(tmp_path), "--out", str(out)]
    assert main(argv) == 3
    cap = capsys.readouterr()
    assert "contract skew" in cap.err and "/reload-plugins" in cap.err and cap.out == ""
    assert not out.exists()


def test_no_subcommand_prints_help_and_exits_2(capsys: pytest.CaptureFixture[str]) -> None:
    assert main([]) == 2
    assert "usage" in capsys.readouterr().err


def test_module_entry_runs() -> None:
    proc = subprocess.run(
        [sys.executable, "-m", "document_repo", "--version"],
        capture_output=True,
        text=True,
        env={**os.environ, "PYTHONPATH": str(TOOL_SRC)},
    )
    assert proc.returncode == 0
    assert json.loads(proc.stdout)["version"] == __version__


def test_emit_stdout_writes_pretty_json(capsys: pytest.CaptureFixture[str]) -> None:
    emit({"k": 1})
    out = capsys.readouterr().out
    assert out == '{\n  "k": 1\n}\n'
    assert json.loads(out) == {"k": 1}


def test_emit_stdout_bytes_path_survives_legacy_encoding(monkeypatch: pytest.MonkeyPatch) -> None:
    # A cp1252 console cannot encode U+2713; emit must write UTF-8 bytes to the buffer instead.
    fake = io.TextIOWrapper(io.BytesIO(), encoding="cp1252")
    monkeypatch.setattr(sys, "stdout", fake)
    emit({"s": "✓"})
    fake.flush()
    assert json.loads(fake.buffer.getvalue().decode("utf-8")) == {"s": "✓"}


def test_emit_file_creates_parents(tmp_path: Path) -> None:
    target = tmp_path / "a" / "b.json"
    emit({"k": 1}, target)
    assert target.is_file()
    assert json.loads(target.read_text(encoding="utf-8")) == {"k": 1}


def test_emit_file_keeps_non_ascii_unescaped(tmp_path: Path) -> None:
    target = tmp_path / "u.json"
    emit({"s": "é—✓"}, target)
    raw = target.read_text(encoding="utf-8")
    assert "é—✓" in raw
    assert "\\u" not in raw
    assert load_json(target) == {"s": "é—✓"}


def test_load_json_reads_emitted_file(tmp_path: Path) -> None:
    target = tmp_path / "data.json"
    emit([1, "two", None], target)
    assert load_json(target) == [1, "two", None]


def test_emit_stdout_non_ascii_without_buffer(monkeypatch: pytest.MonkeyPatch) -> None:
    class NoBuffer:
        def __init__(self) -> None:
            self.chunks: list[str] = []

        def write(self, text: str) -> None:
            self.chunks.append(text)

    fake = NoBuffer()
    monkeypatch.setattr(cli.sys, "stdout", fake)
    emit({"s": "é"})
    assert "".join(fake.chunks) == '{\n  "s": "é"\n}\n'


def test_main_dispatches_to_func(monkeypatch: pytest.MonkeyPatch) -> None:
    def fake_build_parser() -> argparse.ArgumentParser:
        parser = argparse.ArgumentParser(prog="document_repo")
        sub = parser.add_subparsers(dest="cmd")
        p = sub.add_parser("fake")
        p.set_defaults(func=lambda args: 7)
        return parser

    monkeypatch.setattr(cli, "build_parser", fake_build_parser)
    assert main(["fake"]) == 7


# --- a git failure is one stderr line naming the subcommand, and exit 2 (item 5.5) -------------


def _hang_every_git(monkeypatch: pytest.MonkeyPatch) -> None:
    """Make every git process this tool starts a sleeper, and its timeout 0.3 s: a real timeout."""
    import document_repo.gitrun as gitrun

    real = gitrun._popen
    monkeypatch.setattr(gitrun, "READ_TIMEOUT", 0.3)
    monkeypatch.setattr(gitrun, "COMMIT_TIMEOUT", 0.3)
    monkeypatch.setattr(
        gitrun,
        "_popen",
        lambda argv, **kw: real([sys.executable, "-c", "import time; time.sleep(60)"], **kw),
    )


@pytest.fixture
def repo_dir(tmp_path: Path) -> Path:
    repo = tmp_path / "repo"
    repo.mkdir()
    subprocess.run(["git", "init", "-q", str(repo)], check=True, timeout=60)
    return repo


def _argvs(repo: Path) -> list[list[str]]:
    return [
        ["inventory", str(repo)],
        ["verify", "--repo", str(repo), "--changed"],
        ["verify", "--repo", str(repo), "a.py"],
        ["commit", "--repo", str(repo), "--no-content-check", "-m", "x", "--", "a.py"],
        ["backstop", "--repo", str(repo), "--base", "HEAD"],
        ["explorer-status", "--repo", str(repo)],
        ["keep-local", "--repo", str(repo)],
        ["traps", "--repo", str(repo)],
    ]


@pytest.mark.parametrize("index", range(8))
def test_git_timeout_is_one_stderr_line_and_exit_2(
    index: int,
    repo_dir: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    argv = _argvs(repo_dir)[index]
    _hang_every_git(monkeypatch)
    assert main(argv) == 2
    lines = [ln for ln in capsys.readouterr().err.splitlines() if ln.strip()]
    assert len(lines) == 1, lines
    assert "timed out" in lines[0]
    assert re.search(r"git [a-z-]+ timed out after", lines[0]), lines[0]


def test_argvs_cover_the_parametrized_range() -> None:
    assert len(_argvs(Path("."))) == 8


def test_git_failure_names_the_subcommand_and_collapses_lines() -> None:
    from document_repo.gitrun import GitError

    err = GitError("could not restore a.md from abc", "restore")
    assert cli.git_failure("commit", err) == "commit: git restore: could not restore a.md from abc"
    multi = GitError("git diff failed with exit 128: fatal: bad\n  object", "diff")
    assert (
        cli.git_failure("traps", multi) == "traps: git diff failed with exit 128: fatal: bad object"
    )
    # no attribute: the subcommand is read from the message; an out-of-set message gets "?"
    assert cli.git_failure("x", GitError("git ls-tree failed")) == "x: git ls-tree failed"
    assert cli.git_failure("x", GitError("odd")) == "x: git ?: odd"
    # a non-git error is left as it was
    assert cli.git_failure("x", OSError("disk")) == "x: disk"


def test_main_catches_a_git_error_no_handler_caught(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    from document_repo.gitrun import GitTimeout

    def boom(_args: argparse.Namespace) -> int:
        raise GitTimeout("gc", 5)

    monkeypatch.setattr(cli, "_cmd_modules", boom)
    assert main(["modules", "inv.json"]) == 2
    err = capsys.readouterr().err
    assert err == "modules: git gc timed out after 5s\n"
