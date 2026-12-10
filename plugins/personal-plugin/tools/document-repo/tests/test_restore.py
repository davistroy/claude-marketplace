"""``restore``: the skill's file restores, with git hooks off (plan v15 item 7.5).

``git checkout <ref> -- <path>`` and ``git restore --staged`` both run ``post-checkout`` (flag 0)
and ``post-index-change``. The skill restored files that way after every failed verify, every
stray and every module taken out of a batch, so a hook the target commits, reached through a
``core.hooksPath`` that points into the tracked tree, ran each time. Each test that depends on a
git state asserts it first (Entry 085): the hostile-hook tests prove the hooks really run on the
plain git command before they check that ``restore`` runs none.
"""

from __future__ import annotations

import json
import subprocess
from collections.abc import Callable
from pathlib import Path

import pytest

from conftest import GIT_ENV, RUN_BRANCH, run_dir_of, write_hook
from document_repo import session
from document_repo.cli import main
from document_repo.session import RESTORE_KEYS, SessionError

HOOKS = ("post-checkout", "post-index-change", "reference-transaction")


@pytest.fixture
def repo(make_locked_repo: Callable[[dict[str, str | bytes]], Path]) -> Path:
    return make_locked_repo({"a.py": "x = 1\n", "b.py": "y = 2\n", "sub/c.py": "z = 3\n"})


def _restore(capsys: pytest.CaptureFixture[str], repo: Path, *argv: str):
    code = main(["restore", "--repo", str(repo), "--run-dir", str(run_dir_of(repo)), *argv])
    captured = capsys.readouterr()
    return code, (json.loads(captured.out) if captured.out else None), captured.err


def _status(git: Callable[..., str], repo: Path) -> str:
    return git(repo, "--no-optional-locks", "status", "--porcelain", "-uall")


def _hostile_hooks(repo: Path, git: Callable[..., str], marks: Path) -> dict[str, Path]:
    """Commit hooks into ``.githooks`` on the run branch and point ``core.hooksPath`` at them.

    Precondition: a plain ``git checkout HEAD -- <path>`` runs ``post-checkout`` and
    ``post-index-change``, so their absence after ``restore`` means something.
    """
    hooks = repo / ".githooks"
    hooks.mkdir()
    markers = {}
    for name in HOOKS:
        markers[name] = marks / f"ran-{name}"
        write_hook(hooks / name, f'#!/bin/sh\necho ran >> "{markers[name].as_posix()}"\n')
    git(repo, "add", "-A")
    git(repo, "commit", "-q", "-m", "hooks")
    git(repo, "config", "core.hooksPath", ".githooks")
    (repo / "a.py").write_text("x = 99\n", encoding="utf-8", newline="")
    git(repo, "checkout", "HEAD", "--", "a.py")
    assert markers["post-checkout"].exists(), "post-checkout did not run on a file checkout"
    assert markers["post-index-change"].exists(), "post-index-change did not run"
    for marker in markers.values():
        marker.unlink(missing_ok=True)
    return markers


def test_restore_runs_no_committed_hook(
    capsys: pytest.CaptureFixture[str], repo: Path, git: Callable[..., str], tmp_path: Path
) -> None:
    marks = tmp_path / "marks"
    marks.mkdir()
    markers = _hostile_hooks(repo, git, marks)
    (repo / "a.py").write_text("x = 2\n", encoding="utf-8", newline="")
    (repo / "sub" / "c.py").write_text("z = 4\n", encoding="utf-8", newline="")
    git(repo, "add", "sub/c.py")  # runs post-index-change itself: clear the markers after it
    for marker in markers.values():
        marker.unlink(missing_ok=True)
    code, out, err = _restore(capsys, repo, "--", "a.py", "sub/c.py")
    assert code == 0, err
    assert out is not None and list(out) == list(RESTORE_KEYS)
    assert out["paths"] == ["a.py", "sub/c.py"] and out["staged_only"] is False
    assert out["source"] == git(repo, "rev-parse", "HEAD").strip()
    assert _status(git, repo) == ""
    assert not any(m.exists() for m in markers.values()), list(marks.iterdir())


def test_restore_dot_resets_the_whole_tree_and_leaves_untracked_files(
    capsys: pytest.CaptureFixture[str], repo: Path, git: Callable[..., str]
) -> None:
    (repo / "a.py").write_text("x = 2\n", encoding="utf-8", newline="")
    (repo / "b.py").unlink()
    (repo / "new.txt").write_text("artifact\n", encoding="utf-8", newline="")
    code, _, err = _restore(capsys, repo, "--", ".")
    assert code == 0, err
    assert (repo / "a.py").read_text(encoding="utf-8") == "x = 1\n"
    assert (repo / "b.py").read_text(encoding="utf-8") == "y = 2\n"
    assert _status(git, repo) == "?? new.txt\n", "untracked files are git clean's job"


def test_staged_resets_the_index_only(
    capsys: pytest.CaptureFixture[str], repo: Path, git: Callable[..., str]
) -> None:
    (repo / "a.py").write_text("x = 2\n", encoding="utf-8", newline="")
    git(repo, "add", "a.py")
    assert _status(git, repo) == "M  a.py\n"
    code, out, err = _restore(capsys, repo, "--staged", "--", ".")
    assert code == 0, err
    assert out is not None and out["staged_only"] is True
    assert _status(git, repo) == " M a.py\n", "the work tree keeps the edit"
    assert (repo / "a.py").read_text(encoding="utf-8") == "x = 2\n"


def test_source_may_be_the_base_and_brings_back_a_deleted_file(
    capsys: pytest.CaptureFixture[str],
    repo: Path,
    git: Callable[..., str],
    commit_files: Callable[..., str],
) -> None:
    base = (run_dir_of(repo) / "base.txt").read_text(encoding="utf-8").strip()
    commit_files(repo, {"a.py": "# Why: one.\nx = 1\n"}, "comment")
    git(repo, "rm", "-q", "b.py")
    git(repo, "commit", "-q", "-m", "drop b")
    code, out, err = _restore(capsys, repo, "--source", base, "--", "a.py", "b.py")
    assert code == 0, err
    assert out is not None and out["source"] == base
    assert (repo / "a.py").read_text(encoding="utf-8") == "x = 1\n"
    assert (repo / "b.py").read_text(encoding="utf-8") == "y = 2\n"
    assert _status(git, repo) == "M  a.py\nA  b.py\n", "staged, ready for a restore commit"


@pytest.mark.parametrize(
    ("source", "fragment"),
    [
        ("", "is not a commit"),
        ("-x", "is not a commit"),
        ("no-such-ref", "does not name a commit"),
        ("elsewhere", "neither HEAD nor an ancestor"),
    ],
)
def test_a_bad_source_is_refused_and_nothing_changes(
    capsys: pytest.CaptureFixture[str],
    repo: Path,
    git: Callable[..., str],
    commit_files: Callable[..., str],
    source: str,
    fragment: str,
) -> None:
    # A commit that is not HEAD or an ancestor: on a side branch.
    git(repo, "switch", "-q", "-c", "elsewhere")
    commit_files(repo, {"a.py": "x = 5\n"}, "side")
    git(repo, "switch", "-q", RUN_BRANCH)
    (repo / "a.py").write_text("x = 2\n", encoding="utf-8", newline="")
    code, out, err = _restore(capsys, repo, f"--source={source}", "--", "a.py")
    assert code == 2 and out is None
    lines = err.splitlines()
    assert len(lines) == 1 and lines[0].startswith("restore: ") and fragment in lines[0], err
    assert (repo / "a.py").read_text(encoding="utf-8") == "x = 2\n"


@pytest.mark.parametrize("path", ["nope.py", "*.py"])
def test_an_unknown_path_is_refused_literally(
    capsys: pytest.CaptureFixture[str], repo: Path, git: Callable[..., str], path: str
) -> None:
    (repo / "a.py").write_text("x = 2\n", encoding="utf-8", newline="")
    code, out, err = _restore(capsys, repo, "--", path)
    assert code == 2 and out is None
    assert err.startswith("restore: git restore") and "did not match" in err, err
    assert (repo / "a.py").read_text(encoding="utf-8") == "x = 2\n", "no glob reached a.py"


def test_no_path_is_a_usage_error(capsys: pytest.CaptureFixture[str], repo: Path) -> None:
    with pytest.raises(SystemExit) as exc:
        main(["restore", "--repo", str(repo), "--run-dir", str(run_dir_of(repo))])
    assert exc.value.code == 2


def test_the_library_refuses_an_empty_path_and_a_subdirectory(repo: Path) -> None:
    with pytest.raises(SessionError, match="at least one path"):
        session.restore(repo, [])
    with pytest.raises(SessionError, match="no path may be empty"):
        session.restore(repo, ["a.py", ""])
    with pytest.raises(SessionError, match="top level"):
        session.restore(repo / "sub", ["c.py"])


def test_a_failing_ancestry_check_is_a_git_error(
    monkeypatch: pytest.MonkeyPatch, repo: Path
) -> None:
    real = session.run_git

    def failing(top: Path, *args: str, **kwargs: object) -> subprocess.CompletedProcess[bytes]:
        if args[:1] == ("merge-base",):
            return subprocess.CompletedProcess([], 128, b"", b"fatal: broken")
        return real(top, *args, **kwargs)  # type: ignore[arg-type]

    monkeypatch.setattr(session, "run_git", failing)
    with pytest.raises(session.GitError, match="merge-base"):
        session.restore(repo, ["a.py"])


def test_restore_refuses_after_the_branch_was_switched(
    capsys: pytest.CaptureFixture[str], repo: Path, git: Callable[..., str]
) -> None:
    git(repo, "switch", "-q", "-c", "owner-branch")
    (repo / "a.py").write_text("x = 2\n", encoding="utf-8", newline="")
    code, out, err = _restore(capsys, repo, "--", "a.py")
    assert code == 2 and out is None and "not on the run branch" in err, err
    assert (repo / "a.py").read_text(encoding="utf-8") == "x = 2\n"
    assert (
        subprocess.run(
            ["git", "-C", str(repo), "diff", "--quiet"], env=GIT_ENV, timeout=60
        ).returncode
        == 1
    )
