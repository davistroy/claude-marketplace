"""The run lock: ``begin`` and ``end`` (plan v15 item 7.1, D79).

Each test that depends on a git state (a hook that really runs, a branch with a commit, a lock a
competing run holds) asserts that state before the code under test runs: a setup step that fails
quietly would turn an environment difference into a false pass (Entry 085).
"""

from __future__ import annotations

import json
import os
import subprocess
import sys
import threading
from collections.abc import Callable
from datetime import datetime, timezone
from pathlib import Path

import pytest

from conftest import GIT_ENV, write_hook
from document_repo import session
from document_repo.cli import main
from document_repo.session import BEGIN_KEYS, END_KEYS, LOCK_FILE, LOCK_KEYS, SessionError

LAUNCHER = Path(__file__).resolve().parents[1] / "run.py"
BRANCH = "docs/document-repo"


def _lock(repo: Path) -> Path:
    return repo / ".git" / LOCK_FILE


def _run(capsys: pytest.CaptureFixture[str], *argv: str) -> tuple[int, dict | None, str]:
    code = main(list(argv))
    captured = capsys.readouterr()
    return code, (json.loads(captured.out) if captured.out else None), captured.err


def _begin(capsys: pytest.CaptureFixture[str], repo: Path, run_dir: Path, *extra: str):
    return _run(
        capsys, "begin", "--repo", str(repo), "--run-dir", str(run_dir), "--branch", BRANCH, *extra
    )


def _end(capsys: pytest.CaptureFixture[str], repo: Path, run_dir: Path, *extra: str):
    return _run(capsys, "end", "--repo", str(repo), "--run-dir", str(run_dir), *extra)


@pytest.fixture
def repo(make_repo: Callable[[dict[str, str | bytes]], Path]) -> Path:
    return make_repo({"a.py": "x = 1\n"})


@pytest.fixture
def run_dir(tmp_path: Path) -> Path:
    path = tmp_path / "run-1"
    path.mkdir()
    return path


def _head(git: Callable[..., str], repo: Path) -> str:
    return git(repo, "symbolic-ref", "--quiet", "HEAD").strip()


def _branches(git: Callable[..., str], repo: Path) -> set[str]:
    return set(git(repo, "for-each-ref", "--format=%(refname:short)", "refs/heads").split())


def _write_lock(repo: Path, **fields: object) -> dict[str, object]:
    record: dict[str, object] = {
        "run_dir": "/elsewhere/run-0",
        "branch": "docs/old",
        "from": "main",
        "base": "0" * 40,
        "host": "other-host",
        "created": "2026-01-01T00:00:00Z",
    }
    record.update(fields)
    _lock(repo).write_text(json.dumps(record), encoding="utf-8", newline="")
    return record


# --- begin -------------------------------------------------------------------------------------


def test_begin_takes_the_lock_writes_base_and_creates_the_branch(
    capsys: pytest.CaptureFixture[str], repo: Path, run_dir: Path, git: Callable[..., str]
) -> None:
    base = git(repo, "rev-parse", "HEAD").strip()
    code, out, err = _begin(capsys, repo, run_dir)
    assert code == 0, err
    assert out is not None and list(out) == list(BEGIN_KEYS)
    assert out["branch"] == BRANCH and out["from"] == "main" and out["base"] == base
    assert out["run_dir"] == os.path.realpath(run_dir) and out["took_over"] is None
    assert os.path.samefile(out["lock"], _lock(repo))
    assert Path(out["lock"]).is_absolute()
    stored = json.loads(_lock(repo).read_text(encoding="utf-8"))
    assert list(stored) == list(LOCK_KEYS)
    assert stored == {k: out[k] for k in LOCK_KEYS}
    assert (run_dir / "base.txt").read_text(encoding="utf-8") == base + "\n"
    assert _head(git, repo) == f"refs/heads/{BRANCH}"
    assert git(repo, "status", "--porcelain", "-uall") == ""


def test_begin_records_a_detached_head_as_null_and_abort_returns_to_it(
    capsys: pytest.CaptureFixture[str], repo: Path, run_dir: Path, git: Callable[..., str]
) -> None:
    base = git(repo, "rev-parse", "HEAD").strip()
    git(repo, "switch", "-q", "--detach", "HEAD")
    code, out, _ = _begin(capsys, repo, run_dir)
    assert code == 0 and out is not None and out["from"] is None
    code, out, err = _end(capsys, repo, run_dir, "--abort")
    assert code == 0, err
    assert out is not None and out["switched_to"] == base and out["branch_deleted"] is True
    assert git(repo, "rev-parse", "HEAD").strip() == base
    assert (
        subprocess.run(
            ["git", "-C", str(repo), "symbolic-ref", "-q", "HEAD"], capture_output=True, timeout=60
        ).returncode
        == 1
    )  # still detached


def _hostile_hooks(repo: Path, git: Callable[..., str], marks: Path) -> dict[str, Path]:
    """Commit hooks into ``.githooks`` and point ``core.hooksPath`` at that tracked directory."""
    hooks = repo / ".githooks"
    hooks.mkdir()
    markers = {}
    for name in ("post-checkout", "reference-transaction", "post-index-change"):
        markers[name] = marks / f"ran-{name}"
        write_hook(hooks / name, f'#!/bin/sh\necho ran >> "{markers[name].as_posix()}"\n')
    git(repo, "add", "-A")
    git(repo, "commit", "-q", "-m", "hooks")
    git(repo, "config", "core.hooksPath", ".githooks")
    # Precondition: the hooks really run on a plain switch, so their absence below means
    # something. Then undo the probe and clear the markers.
    git(repo, "switch", "-q", "-c", "probe")
    assert markers["post-checkout"].exists(), "the post-checkout hook did not run: no test"
    assert markers["reference-transaction"].exists(), "reference-transaction did not run"
    git(repo, "switch", "-q", "main")
    git(repo, "branch", "-q", "-D", "probe")
    # A plain ``git status`` refreshes the index, which runs post-index-change: check first.
    assert git(repo, "status", "--porcelain", "-uall") == ""
    for marker in markers.values():
        marker.unlink(missing_ok=True)
    return markers


def test_begin_and_abort_run_no_committed_hook(
    capsys: pytest.CaptureFixture[str],
    repo: Path,
    run_dir: Path,
    git: Callable[..., str],
    tmp_path: Path,
) -> None:
    marks = tmp_path / "marks"
    marks.mkdir()
    markers = _hostile_hooks(repo, git, marks)
    code, _, err = _begin(capsys, repo, run_dir)
    assert code == 0, err
    assert _head(git, repo) == f"refs/heads/{BRANCH}"
    assert not any(m.exists() for m in markers.values()), list(marks.iterdir())
    code, out, err = _end(capsys, repo, run_dir, "--abort")
    assert code == 0, err
    assert out is not None and out["switched_to"] == "main" and out["branch_deleted"]
    assert _head(git, repo) == "refs/heads/main"
    assert BRANCH not in _branches(git, repo)
    assert not any(m.exists() for m in markers.values()), list(marks.iterdir())


def test_a_second_begin_exits_2_and_names_the_first_run(
    capsys: pytest.CaptureFixture[str], repo: Path, run_dir: Path, tmp_path: Path
) -> None:
    assert _begin(capsys, repo, run_dir)[0] == 0
    other = tmp_path / "run-2"
    other.mkdir()
    before = _lock(repo).read_bytes()
    code, out, err = _run(
        capsys, "begin", "--repo", str(repo), "--run-dir", str(other), "--branch", "docs/two"
    )
    assert code == 2 and out is None
    assert os.path.realpath(run_dir) in err
    assert f"on host {session._host()}" in err
    assert "s ago)" in err  # the age
    assert err.count("\n") == 1, err
    assert _lock(repo).read_bytes() == before
    assert not (other / "base.txt").exists()


def test_two_concurrent_begins_give_exactly_one_lock(repo: Path, tmp_path: Path) -> None:
    """Two processes, released together: one exits 0, the other exits 2, one lock remains."""
    runs = []
    for n in range(2):
        path = tmp_path / f"race-{n}"
        path.mkdir()
        runs.append(path)
    gate = tmp_path / "go"
    # Each child waits for the gate file, so both start begin at the same moment.
    starter = (
        "import os, runpy, sys, time\n"
        f"while not os.path.exists({str(gate)!r}): time.sleep(0.001)\n"
        f"sys.argv = [{str(LAUNCHER)!r}] + sys.argv[1:]\n"
        f"runpy.run_path({str(LAUNCHER)!r}, run_name='__main__')\n"
    )
    procs = [
        subprocess.Popen(
            [sys.executable, "-I", "-S", "-c", starter, "begin", "--repo", str(repo),
             "--run-dir", str(run), "--branch", BRANCH],
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            env=GIT_ENV,
        )
        for run in runs
    ]  # fmt: skip
    gate.write_text("go", encoding="utf-8", newline="")
    results = [(p.wait(timeout=120), *p.communicate(timeout=60)) for p in procs]
    codes = sorted(code for code, _, _ in results)
    assert codes == [0, 2], results
    winner = next(i for i, (code, _, _) in enumerate(results) if code == 0)
    loser_err = results[1 - winner][2].decode()
    held = json.loads(_lock(repo).read_text(encoding="utf-8"))
    assert held["run_dir"] == os.path.realpath(runs[winner])
    assert "held by run" in loser_err or "already exists" in loser_err, loser_err
    assert (runs[winner] / "base.txt").exists() and not (runs[1 - winner] / "base.txt").exists()


def test_two_threads_racing_get_exactly_one_success(repo: Path, tmp_path: Path) -> None:
    barrier = threading.Barrier(2)
    outcomes: list[object] = []

    def go(n: int) -> None:
        path = tmp_path / f"thread-{n}"
        path.mkdir()
        barrier.wait()
        try:
            outcomes.append(session.begin(repo, path, f"docs/t{n}"))
        except (SessionError, OSError) as exc:  # a GitError too: the loser's switch may fail
            outcomes.append(exc)

    threads = [threading.Thread(target=go, args=(n,)) for n in range(2)]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join(timeout=120)
    assert sum(isinstance(o, dict) for o in outcomes) == 1, outcomes
    assert len(outcomes) == 2


def test_the_loser_of_the_exclusive_create_refuses_and_changes_nothing(
    monkeypatch: pytest.MonkeyPatch, repo: Path, run_dir: Path, git: Callable[..., str]
) -> None:
    """Deterministic: another run creates the lock after the check and before ``O_EXCL``."""
    real = session._branch_exists

    def and_another_run_wins(top: Path, branch: str) -> bool:
        _write_lock(repo, run_dir="/winner/run", host=session._host())
        return real(top, branch)

    monkeypatch.setattr(session, "_branch_exists", and_another_run_wins)
    with pytest.raises(SessionError, match="another run took the lock first") as caught:
        session.begin(repo, run_dir, BRANCH)
    assert "/winner/run" in str(caught.value)
    assert json.loads(_lock(repo).read_text(encoding="utf-8"))["run_dir"] == "/winner/run"
    assert BRANCH not in _branches(git, repo)
    assert not (run_dir / "base.txt").exists()


def test_the_loser_names_the_lock_even_when_it_vanished_again(
    monkeypatch: pytest.MonkeyPatch, repo: Path, run_dir: Path
) -> None:
    def exists(lock: Path, record: dict[str, object]) -> None:
        raise FileExistsError(lock)

    monkeypatch.setattr(session, "_create", exists)
    with pytest.raises(SessionError, match=f"{LOCK_FILE} exists: another run took the lock"):
        session.begin(repo, run_dir, BRANCH)


@pytest.mark.parametrize(
    ("setup", "message"),
    [
        (
            lambda repo, git: (repo / "new.txt").write_text("x", encoding="utf-8", newline=""),
            "not clean (new.txt)",
        ),
        (
            lambda repo, git: (repo / "a.py").write_text("y = 2\n", encoding="utf-8", newline=""),
            "not clean (a.py)",
        ),
        (lambda repo, git: git(repo, "branch", BRANCH), f"branch {BRANCH} already exists"),
    ],
    ids=["untracked", "modified", "branch-exists"],
)
def test_begin_refuses_a_dirty_tree_or_an_existing_branch(
    capsys: pytest.CaptureFixture[str],
    repo: Path,
    run_dir: Path,
    git: Callable[..., str],
    setup: Callable[[Path, Callable[..., str]], object],
    message: str,
) -> None:
    setup(repo, git)
    code, out, err = _begin(capsys, repo, run_dir)
    assert code == 2 and out is None and message in err, err
    assert not _lock(repo).exists()
    assert _head(git, repo) == "refs/heads/main"


@pytest.mark.parametrize("name", ["-x", " ", "a..b", "bad name", "@{-1}", "x.lock"])
def test_begin_refuses_a_bad_branch_name(
    capsys: pytest.CaptureFixture[str], repo: Path, run_dir: Path, name: str
) -> None:
    code, _, err = _run(
        capsys, "begin", "--repo", str(repo), "--run-dir", str(run_dir), f"--branch={name}"
    )
    assert code == 2 and "not a" in err and "branch name" in err, err
    assert not _lock(repo).exists()


def test_begin_refuses_a_run_dir_that_is_not_a_directory(
    capsys: pytest.CaptureFixture[str], repo: Path, tmp_path: Path
) -> None:
    code, _, err = _begin(capsys, repo, tmp_path / "missing")
    assert code == 2 and "--run-dir is not a directory" in err
    assert not _lock(repo).exists()


def test_begin_and_end_refuse_a_path_that_is_not_the_top_level(
    capsys: pytest.CaptureFixture[str], repo: Path, run_dir: Path, tmp_path: Path
) -> None:
    sub = repo / "sub"
    sub.mkdir()
    code, _, err = _begin(capsys, sub, run_dir)
    assert code == 2 and "top level" in err
    plain = tmp_path / "plain"
    plain.mkdir()
    assert _end(capsys, plain, run_dir)[0] == 2
    code, _, err = _end(capsys, tmp_path / "nowhere", run_dir)
    assert code == 2 and "--repo is not a directory" in err


def test_begin_refuses_a_repository_without_a_commit(
    capsys: pytest.CaptureFixture[str], tmp_path: Path, run_dir: Path, git: Callable[..., str]
) -> None:
    empty = tmp_path / "empty"
    empty.mkdir()
    git(empty, "init", "-q", "-b", "main")
    code, _, err = _begin(capsys, empty, run_dir)
    assert code == 2 and "names no commit" in err
    assert not _lock(empty).exists()


@pytest.mark.parametrize("arg", ["--repo", "--run-dir"])
def test_an_empty_path_argument_is_a_usage_error(
    capsys: pytest.CaptureFixture[str], repo: Path, run_dir: Path, arg: str
) -> None:
    values = {"--repo": str(repo), "--run-dir": str(run_dir)}
    values[arg] = ""
    with pytest.raises(SystemExit) as caught:
        main(["begin", "--branch", BRANCH, *(x for kv in values.items() for x in kv)])
    assert caught.value.code == 2
    assert "empty" in capsys.readouterr().err


def test_a_failed_switch_leaves_no_lock(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str], repo: Path, run_dir: Path
) -> None:
    real = session._git

    def fail_switch(top: Path, *args: str, config: dict[str, str] | None = None) -> str:
        if args[0] == "switch":
            return real(top, "switch", "--no-such-option", config=config)
        return real(top, *args, config=config)

    monkeypatch.setattr(session, "_git", fail_switch)
    code, out, err = _begin(capsys, repo, run_dir)
    assert code == 2 and out is None
    assert err.startswith("begin: git switch") and err.count("\n") == 1, err
    assert not _lock(repo).exists()


def test_a_git_timeout_in_begin_is_one_line_and_exit_2(
    hang_git: Callable[..., list[list[str]]],
    capsys: pytest.CaptureFixture[str],
    repo: Path,
    run_dir: Path,
) -> None:
    hang_git("status")
    code, out, err = _begin(capsys, repo, run_dir)
    assert code == 2 and out is None
    assert err == "begin: git status timed out after 1s\n"
    assert not _lock(repo).exists()


def test_begin_works_with_no_git_identity(
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
    repo: Path,
    run_dir: Path,
    tmp_path: Path,
    git: Callable[..., str],
) -> None:
    """A CI runner has no user.name/user.email: creating and deleting a branch needs none."""
    home = tmp_path / "home"
    home.mkdir()
    monkeypatch.setenv("HOME", str(home))
    monkeypatch.setenv("GIT_CONFIG_GLOBAL", os.devnull)
    monkeypatch.setenv("GIT_CONFIG_NOSYSTEM", "1")
    for name in ("EMAIL", "GIT_AUTHOR_NAME", "GIT_AUTHOR_EMAIL", "GIT_COMMITTER_NAME",
                 "GIT_COMMITTER_EMAIL"):  # fmt: skip
        monkeypatch.delenv(name, raising=False)
    no_ident = subprocess.run(
        ["git", "-C", str(repo), "config", "user.email"], capture_output=True, timeout=60
    )
    assert no_ident.returncode == 1, "this test needs a git with no identity configured"
    assert _begin(capsys, repo, run_dir)[0] == 0
    code, _, err = _end(capsys, repo, run_dir, "--abort")
    assert code == 0, err
    assert BRANCH not in _branches(git, repo)


# --- take-over ---------------------------------------------------------------------------------


def test_take_over_replaces_a_lock_from_this_host(
    capsys: pytest.CaptureFixture[str], repo: Path, run_dir: Path, tmp_path: Path
) -> None:
    old = tmp_path / "run-0"  # gone: never created
    _write_lock(repo, run_dir=os.path.realpath(old), host=session._host().upper())
    code, out, err = _begin(capsys, repo, run_dir, "--take-over", str(old))
    assert code == 0, err
    assert out is not None and out["took_over"] == os.path.realpath(old)
    held = json.loads(_lock(repo).read_text(encoding="utf-8"))
    assert held["run_dir"] == os.path.realpath(run_dir)
    assert [p.name for p in _lock(repo).parent.iterdir() if LOCK_FILE in p.name] == [LOCK_FILE]


def test_take_over_from_another_host_is_refused(
    capsys: pytest.CaptureFixture[str], repo: Path, run_dir: Path
) -> None:
    record = _write_lock(repo, host="other-host")
    before = _lock(repo).read_bytes()
    code, _, err = _begin(capsys, repo, run_dir, "--take-over", str(record["run_dir"]))
    assert code == 2 and "created on host other-host" in err, err
    assert _lock(repo).read_bytes() == before


def test_take_over_must_name_the_lock_s_run(
    capsys: pytest.CaptureFixture[str], repo: Path, run_dir: Path, tmp_path: Path
) -> None:
    _write_lock(repo, host=session._host())
    before = _lock(repo).read_bytes()
    code, _, err = _begin(capsys, repo, run_dir, "--take-over", str(tmp_path / "another"))
    assert code == 2 and "does not name the lock's run" in err, err
    assert _lock(repo).read_bytes() == before


def test_take_over_without_a_lock_is_a_plain_begin(
    capsys: pytest.CaptureFixture[str], repo: Path, run_dir: Path, tmp_path: Path
) -> None:
    code, out, _ = _begin(capsys, repo, run_dir, "--take-over", str(tmp_path / "run-0"))
    assert code == 0 and out is not None and out["took_over"] is None


def test_take_over_keeps_the_other_checks(
    capsys: pytest.CaptureFixture[str], repo: Path, run_dir: Path
) -> None:
    record = _write_lock(repo, host=session._host())
    (repo / "dirty.txt").write_text("x", encoding="utf-8", newline="")
    before = _lock(repo).read_bytes()
    code, _, err = _begin(capsys, repo, run_dir, "--take-over", str(record["run_dir"]))
    assert code == 2 and "not clean" in err
    assert _lock(repo).read_bytes() == before


# --- a lock this tool did not write ------------------------------------------------------------


@pytest.mark.parametrize(
    "content",
    [
        b"not json",
        b"\xff\xfe",
        b"[]",
        json.dumps({"run_dir": "x"}).encode(),
        json.dumps(dict.fromkeys(LOCK_KEYS, 1)).encode(),
        json.dumps({**dict.fromkeys(LOCK_KEYS, "s"), "from": 3}).encode(),
        b" " * (session._LOCK_MAX + 1),
    ],
    ids=["text", "bytes", "list", "keys", "types", "from-type", "huge"],
)
def test_an_unreadable_lock_is_refused_by_begin_and_end(
    capsys: pytest.CaptureFixture[str], repo: Path, run_dir: Path, content: bytes
) -> None:
    _lock(repo).write_bytes(content)
    for code, _, err in (_begin(capsys, repo, run_dir), _end(capsys, repo, run_dir)):
        assert code == 2 and "not a lock file this tool wrote" in err, err
    assert _lock(repo).read_bytes() == content


@pytest.mark.skipif(not hasattr(os, "O_NOFOLLOW"), reason="O_NOFOLLOW is POSIX")
def test_a_symlink_at_the_lock_path_is_never_followed(
    capsys: pytest.CaptureFixture[str], repo: Path, run_dir: Path, tmp_path: Path
) -> None:
    target = tmp_path / "elsewhere.json"
    _lock(repo).symlink_to(target)
    code, _, err = _begin(capsys, repo, run_dir)
    assert code == 2 and "not a lock file this tool wrote" in err, err
    assert not target.exists()
    with pytest.raises(OSError):
        session._create(_lock(repo), {"run_dir": "x"})
    assert not target.exists()


def test_a_failed_lock_write_removes_the_lock(
    monkeypatch: pytest.MonkeyPatch, repo: Path, tmp_path: Path
) -> None:
    lock = tmp_path / LOCK_FILE

    def broken(fd: int) -> None:
        raise OSError("disk full")

    monkeypatch.setattr(session.os, "fsync", broken)
    with pytest.raises(OSError, match="disk full"):
        session._create(lock, {"run_dir": "x"})
    assert not lock.exists()


# --- end ---------------------------------------------------------------------------------------


def test_end_releases_the_lock_and_keeps_the_branch(
    capsys: pytest.CaptureFixture[str],
    repo: Path,
    run_dir: Path,
    git: Callable[..., str],
    commit_files: Callable[..., str],
) -> None:
    assert _begin(capsys, repo, run_dir)[0] == 0
    commit_files(repo, {"a.py": "x = 1  # one\n"}, "comment")
    code, out, err = _end(capsys, repo, run_dir)
    assert code == 0, err
    assert out is not None and list(out) == list(END_KEYS)
    assert out["aborted"] is False and out["switched_to"] is None
    assert out["branch_deleted"] is False
    assert not _lock(repo).exists()
    assert _head(git, repo) == f"refs/heads/{BRANCH}"
    assert [p.name for p in _lock(repo).parent.iterdir() if LOCK_FILE in p.name] == []


def test_end_abort_keeps_a_branch_with_commits_and_exits_2(
    capsys: pytest.CaptureFixture[str],
    repo: Path,
    run_dir: Path,
    git: Callable[..., str],
    commit_files: Callable[..., str],
) -> None:
    assert _begin(capsys, repo, run_dir)[0] == 0
    tip = commit_files(repo, {"a.py": "x = 1  # one\n"}, "comment")
    base = (run_dir / "base.txt").read_text(encoding="utf-8").strip()
    assert git(repo, "rev-list", "--count", f"{base}..{tip}").strip() == "1"  # precondition
    before = _lock(repo).read_bytes()
    code, out, err = _end(capsys, repo, run_dir, "--abort")
    assert code == 2 and out is None
    assert "1 commit(s) beyond base" in err and err.count("\n") == 1, err
    assert git(repo, "rev-parse", f"refs/heads/{BRANCH}").strip() == tip
    assert _head(git, repo) == f"refs/heads/{BRANCH}"
    assert _lock(repo).read_bytes() == before


def test_end_abort_refuses_a_dirty_tree(
    capsys: pytest.CaptureFixture[str], repo: Path, run_dir: Path, git: Callable[..., str]
) -> None:
    assert _begin(capsys, repo, run_dir)[0] == 0
    (repo / "a.py").write_text("x = 2\n", encoding="utf-8", newline="")
    code, _, err = _end(capsys, repo, run_dir, "--abort")
    assert code == 2 and "not clean (a.py)" in err, err
    assert _head(git, repo) == f"refs/heads/{BRANCH}" and _lock(repo).exists()


def test_end_abort_after_the_owner_switched_away_only_deletes_the_branch(
    capsys: pytest.CaptureFixture[str], repo: Path, run_dir: Path, git: Callable[..., str]
) -> None:
    assert _begin(capsys, repo, run_dir)[0] == 0
    git(repo, "switch", "-q", "main")
    code, out, err = _end(capsys, repo, run_dir, "--abort")
    assert code == 0, err
    assert out is not None and out["switched_to"] is None and out["branch_deleted"] is True
    assert BRANCH not in _branches(git, repo) and not _lock(repo).exists()


def test_end_abort_when_the_branch_is_already_gone(
    capsys: pytest.CaptureFixture[str], repo: Path, run_dir: Path, git: Callable[..., str]
) -> None:
    assert _begin(capsys, repo, run_dir)[0] == 0
    git(repo, "switch", "-q", "main")
    git(repo, "branch", "-q", "-D", BRANCH)
    code, out, _ = _end(capsys, repo, run_dir, "--abort")
    assert code == 0 and out is not None
    assert out["switched_to"] is None and out["branch_deleted"] is False
    assert not _lock(repo).exists()


def test_end_abort_fails_when_the_from_branch_is_gone(
    capsys: pytest.CaptureFixture[str], repo: Path, run_dir: Path, git: Callable[..., str]
) -> None:
    git(repo, "branch", "side")
    git(repo, "switch", "-q", "side")
    assert _begin(capsys, repo, run_dir)[0] == 0
    git(repo, "branch", "-q", "-D", "side")
    code, _, err = _end(capsys, repo, run_dir, "--abort")
    assert code == 2 and err.startswith("end: git switch"), err
    assert BRANCH in _branches(git, repo) and _lock(repo).exists()


def test_end_refuses_another_run_s_lock(
    capsys: pytest.CaptureFixture[str], repo: Path, run_dir: Path, tmp_path: Path
) -> None:
    assert _begin(capsys, repo, run_dir)[0] == 0
    before = _lock(repo).read_bytes()
    code, _, err = _end(capsys, repo, tmp_path / "run-2", "--abort")
    assert code == 2 and "belongs to another run" in err and os.path.realpath(run_dir) in err
    assert _lock(repo).read_bytes() == before


def test_end_refuses_when_there_is_no_lock(
    capsys: pytest.CaptureFixture[str], repo: Path, run_dir: Path
) -> None:
    code, _, err = _end(capsys, repo, run_dir)
    assert code == 2 and "no run lock" in err


def test_end_matches_the_run_dir_by_path_not_spelling(
    capsys: pytest.CaptureFixture[str], repo: Path, run_dir: Path
) -> None:
    assert _begin(capsys, repo, run_dir)[0] == 0
    spelled = run_dir / ".." / run_dir.name
    assert _end(capsys, repo, spelled)[0] == 0


# --- the release step: never remove a lock other than the one read -----------------------------


def test_claim_puts_back_a_lock_replaced_meanwhile(repo: Path) -> None:
    _write_lock(repo, run_dir="/newer/run")
    newer = _lock(repo).read_bytes()
    with pytest.raises(SessionError, match="replaced by another run"):
        session._claim(_lock(repo), b"what was read before")
    assert _lock(repo).read_bytes() == newer
    assert [p.name for p in _lock(repo).parent.iterdir() if LOCK_FILE in p.name] == [LOCK_FILE]


def test_claim_refuses_a_lock_removed_meanwhile(repo: Path) -> None:
    with pytest.raises(SessionError, match="removed by another run"):
        session._claim(_lock(repo), b"x")


# --- helpers -----------------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("created", "expected"),
    [
        ("2026-12-10T12:00:00Z", "0s"),
        ("2026-12-10T11:59:15Z", "45s"),
        ("2026-12-10T11:47:30Z", "12m 30s"),
        ("2026-12-10T08:48:00Z", "3h 12m"),
        ("2026-12-08T09:00:00Z", "2d 3h"),
        ("2026-12-10T12:00:05Z", "created in the future"),
        ("yesterday", "unknown age"),
        (None, "unknown age"),
    ],
)
def test_age(created: object, expected: str) -> None:
    now = datetime(2026, 12, 10, 12, 0, 0, tzinfo=timezone.utc)
    assert session.age(created, now) == expected


def test_age_defaults_to_now() -> None:
    assert session.age(session._now().strftime(session._TIME_FORMAT)) in {"0s", "1s"}


def test_unexpected_git_failures_raise(monkeypatch: pytest.MonkeyPatch, repo: Path) -> None:
    def failing(*args: object, **kwargs: object) -> subprocess.CompletedProcess[bytes]:
        return subprocess.CompletedProcess([], 128, b"", b"fatal: broken")

    monkeypatch.setattr(session, "run_git", failing)
    with pytest.raises(session.GitError, match="show-ref"):
        session._branch_exists(repo, "x")
    with pytest.raises(session.GitError, match="symbolic-ref"):
        session._head_branch(repo)
    with pytest.raises(session.GitError, match="git status"):
        session._git(repo, "status")
