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
from conftest import RUN_BRANCH, WRITERS, run_dir_of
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
    assert __version__ == json.loads(PLUGIN_JSON.read_text(encoding="utf-8"))["version"]
    assert __version__ != "0.1.0"


@pytest.mark.parametrize("content", [None, "{broken", "[]", '{"version": ""}', '{"version": 3}'])
def test_plugin_version_is_unknown_when_unreadable(tmp_path: Path, content: str | None) -> None:
    path = tmp_path / "plugin.json"
    if content is not None:
        path.write_text(content, encoding="utf-8", newline="")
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
        encoding="utf-8",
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
    # The writers' run check is their first git call, so a hung git stops them there.
    run = ["--run-dir", str(repo.parent / "run")]
    return [
        ["inventory", str(repo)],
        ["verify", "--repo", str(repo), "--changed"],
        ["verify", "--repo", str(repo), "a.py"],
        ["commit", "--repo", str(repo), *run, "--no-content-check", "-m", "x", "--", "a.py"],
        ["backstop", "--repo", str(repo), "--base", "HEAD", *run],
        ["explorer-status", "--repo", str(repo)],
        ["keep-local", "--repo", str(repo), *run],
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


# --- D79: every writer checks the run lock and the branch before it touches the target ----------

#: A repository every writer can succeed in: ``data/`` keeps a kept-local explorer's data out.
WRITER_FILES: dict[str, str | bytes] = {".gitignore": "data/\n", "a.py": "x = 1\n"}
FIXTURE_MODEL = Path(__file__).parent / "fixtures" / "sample_model.json"


@pytest.fixture
def git_identity(monkeypatch: pytest.MonkeyPatch) -> None:
    """``commit`` runs plain git: an identity, and no global or system config."""
    monkeypatch.setenv("GIT_CONFIG_GLOBAL", os.devnull)
    monkeypatch.setenv("GIT_CONFIG_NOSYSTEM", "1")
    for role in ("AUTHOR", "COMMITTER"):
        monkeypatch.setenv(f"GIT_{role}_NAME", "test")
        monkeypatch.setenv(f"GIT_{role}_EMAIL", "test@example.com")


def _writer_argv(writer: str, repo: Path, git) -> list[str]:
    """Set ``repo`` up so ``writer`` succeeds, and return its argv without ``--run-dir``."""
    from document_repo import build

    side = repo.parent / f"{repo.name}-inputs"
    side.mkdir(exist_ok=True)
    if writer == "build":
        model = json.loads(FIXTURE_MODEL.read_text(encoding="utf-8"))
        model["meta"]["source_commit"] = git(repo, "rev-parse", "HEAD").strip()
        (side / "model.json").write_text(json.dumps(model), encoding="utf-8", newline="")
        return ["build", "--model", str(side / "model.json"), "--explorer-dir"] + [
            str(repo / "explorer"),
            "--repo",
            str(repo),
        ]
    if writer == "upsert-section":
        (side / "body.md").write_text("Generated.\n", encoding="utf-8", newline="")
        return ["upsert-section", "--repo", str(repo), "--file", str(repo / "README.md")] + [
            "--section",
            "overview",
            "--content-file",
            str(side / "body.md"),
        ]
    if writer == "commit":
        (repo / "a.py").write_text("# Why: x is the answer.\nx = 1\n", encoding="utf-8", newline="")
        git(repo, "add", "a.py")  # staged already: a refusal must leave the index as it is
        return ["commit", "--repo", str(repo), "--verify-against", "HEAD", "-m", "docs"] + [
            "--",
            "a.py",
        ]
    if writer == "backstop":
        base = (run_dir_of(repo) / "base.txt").read_text(encoding="utf-8").strip()
        return ["backstop", "--repo", str(repo), "--base", base]
    if writer == "restore":
        (repo / "a.py").write_text("x = 2\n", encoding="utf-8", newline="")
        git(repo, "add", "a.py")  # staged already: a refusal must leave the index as it is
        return ["restore", "--repo", str(repo), "--", "a.py"]
    assert writer == "keep-local"
    build.install_template(build.TEMPLATE_DIR, repo / "explorer")
    build.write_explorer_data(
        json.loads(FIXTURE_MODEL.read_text(encoding="utf-8")), repo / "explorer" / "data"
    )
    return ["keep-local", "--repo", str(repo)]


def _snapshot(repo: Path, git) -> tuple[str, str, bytes, dict[str, bytes]]:
    """HEAD, the branch, the index, and every file outside ``.git``, ignored ones included."""
    files = {
        path.relative_to(repo).as_posix(): path.read_bytes()
        for path in sorted(repo.rglob("*"))
        if path.is_file() and ".git" not in path.relative_to(repo).parts
    }
    return (
        git(repo, "rev-parse", "HEAD").strip(),
        git(repo, "symbolic-ref", "-q", "HEAD").strip(),
        (repo / ".git" / "index").read_bytes(),
        files,
    )


def _with(argv: list[str], run_dir: Path) -> list[str]:
    """``argv`` with ``--run-dir`` right after the subcommand, ahead of any ``--``."""
    return [argv[0], "--run-dir", str(run_dir), *argv[1:]]


def _refused(capsys: pytest.CaptureFixture[str], argv: list[str], writer: str) -> str:
    assert main(argv) == 2
    captured = capsys.readouterr()
    lines = [ln for ln in captured.err.splitlines() if ln.strip()]
    assert len(lines) == 1 and lines[0].startswith(f"{writer}: "), captured.err
    assert captured.out == "", "a refusal prints no JSON"
    return lines[0]


def _accepted(capsys: pytest.CaptureFixture[str], argv: list[str]) -> None:
    code = main(argv)
    captured = capsys.readouterr()
    assert code == 0, captured.err


@pytest.mark.parametrize("writer", sorted(WRITERS))
def test_every_writer_refuses_a_lock_another_run_holds(
    writer: str, make_locked_repo, git, git_identity, tmp_path: Path, capsys
) -> None:
    repo = make_locked_repo(WRITER_FILES)
    argv = _writer_argv(writer, repo, git)
    other = tmp_path / "another-run"
    other.mkdir()
    before = _snapshot(repo, git)
    line = _refused(capsys, _with(argv, other), writer)
    assert "does not hold the lock" in line and str(run_dir_of(repo).resolve()) in line, line
    assert _snapshot(repo, git) == before
    # The control: the run that holds the lock is accepted with the same argv.
    _accepted(capsys, _with(argv, run_dir_of(repo)))


@pytest.mark.parametrize("writer", sorted(WRITERS))
def test_every_writer_refuses_when_head_left_the_run_branch(
    writer: str, make_locked_repo, git, git_identity, capsys
) -> None:
    repo = make_locked_repo(WRITER_FILES)
    argv = _with(_writer_argv(writer, repo, git), run_dir_of(repo))
    git(repo, "switch", "-q", "-c", "elsewhere")  # the owner switched branches mid-run
    assert git(repo, "symbolic-ref", "--short", "HEAD").strip() == "elsewhere"
    before = _snapshot(repo, git)
    line = _refused(capsys, argv, writer)
    assert f"not on the run branch {RUN_BRANCH}" in line and "elsewhere" in line, line
    assert _snapshot(repo, git) == before, "nothing was written, the index included"
    git(repo, "switch", "-q", RUN_BRANCH)
    _accepted(capsys, argv)


@pytest.mark.parametrize("writer", sorted(WRITERS))
def test_every_writer_refuses_without_a_lock(
    writer: str, make_locked_repo, git, git_identity, capsys
) -> None:
    from document_repo.session import end

    repo = make_locked_repo(WRITER_FILES)
    argv = _with(_writer_argv(writer, repo, git), run_dir_of(repo))
    end(repo, run_dir_of(repo))  # the run already ended: the lock is gone, the branch stays
    assert not (repo / ".git" / "document-repo.lock").exists()
    before = _snapshot(repo, git)
    assert "no run lock" in _refused(capsys, argv, writer)
    assert _snapshot(repo, git) == before


def test_commit_refuses_a_detached_head_before_touching_the_index(
    make_locked_repo, git, git_identity, capsys
) -> None:
    repo = make_locked_repo(WRITER_FILES)
    argv = _with(_writer_argv("commit", repo, git), run_dir_of(repo))
    git(repo, "switch", "-q", "--detach")
    index = (repo / ".git" / "index").read_bytes()
    head = git(repo, "rev-parse", "HEAD").strip()
    assert "HEAD is detached" in _refused(capsys, argv, "commit")
    assert (repo / ".git" / "index").read_bytes() == index
    assert git(repo, "rev-parse", "HEAD").strip() == head


def test_backstop_refuses_a_base_that_is_not_the_locks(
    make_locked_repo, git, commit_files, capsys
) -> None:
    repo = make_locked_repo(WRITER_FILES)
    base = (run_dir_of(repo) / "base.txt").read_text(encoding="utf-8").strip()
    later = commit_files(repo, {"NOTES.md": "notes\n"}, "notes")
    run = ["--run-dir", str(run_dir_of(repo))]
    for wrong in (later, base[:12], base.upper(), "HEAD~1"):
        line = _refused(
            capsys, ["backstop", "--repo", str(repo), "--base", wrong, *run], "backstop"
        )
        assert f"is not this run's base {base}" in line, line
    _accepted(capsys, ["backstop", "--repo", str(repo), "--base", base, *run])


def test_a_writing_build_needs_a_run_dir_and_validate_only_does_not(
    make_locked_repo, git, capsys
) -> None:
    repo = make_locked_repo(WRITER_FILES)
    argv = _writer_argv("build", repo, git)
    assert main(argv) == 2
    assert capsys.readouterr().err == "build: --run-dir is required unless --validate-only\n"
    assert not (repo / "explorer").exists()
    assert main([*argv, "--validate-only"]) == 0


def test_build_refuses_an_explorer_dir_outside_the_locked_repo(
    make_locked_repo, git, tmp_path: Path, capsys
) -> None:
    repo = make_locked_repo(WRITER_FILES)
    argv = _writer_argv("build", repo, git)
    outside = tmp_path / "elsewhere" / "explorer"
    argv[argv.index("--explorer-dir") + 1] = str(outside)
    line = _refused(capsys, _with(argv, run_dir_of(repo)), "build")
    assert "not inside a git work tree" in line, line
    assert not outside.exists()


def test_upsert_section_without_repo_checks_the_tree_that_holds_the_file(
    make_locked_repo, git, tmp_path: Path, capsys
) -> None:
    repo = make_locked_repo(WRITER_FILES)
    argv = _writer_argv("upsert-section", repo, git)
    del argv[1:3]  # no --repo: the work tree holding --file is checked
    assert "--repo" not in argv
    other = tmp_path / "another-run"
    other.mkdir()
    assert "does not hold the lock" in _refused(capsys, _with(argv, other), "upsert-section")
    assert not (repo / "README.md").exists()
    _accepted(capsys, _with(argv, run_dir_of(repo)))
    assert "Generated." in (repo / "README.md").read_text(encoding="utf-8")
    loose = tmp_path / "loose" / "README.md"
    line = _refused(
        capsys,
        ["upsert-section", "--file", str(loose), "--section", "overview"]
        + ["--content-file", str(repo.parent / f"{repo.name}-inputs" / "body.md")]
        + ["--run-dir", str(run_dir_of(repo))],
        "upsert-section",
    )
    assert "not inside a git work tree" in line, line


def test_build_refuses_a_repo_that_does_not_hold_the_explorer_dir(
    make_locked_repo, git, tmp_path: Path, capsys
) -> None:
    repo = make_locked_repo(WRITER_FILES)
    argv = _writer_argv("build", repo, git)
    # A clone holds the same commits, so without the check its manifest would be recorded and
    # written into an explorer the --repo does not hold.
    clone = tmp_path / "clone"
    git(tmp_path, "clone", "-q", str(repo), str(clone))
    argv[argv.index("--repo") + 1] = str(clone)
    line = _refused(capsys, _with(argv, run_dir_of(repo)), "build")
    assert "top level of a git work tree holding --explorer-dir" in line, line
    assert not (repo / "explorer").exists()
