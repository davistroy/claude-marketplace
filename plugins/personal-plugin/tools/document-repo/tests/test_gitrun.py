"""The git runner: timeouts, process-tree kill, stdin, environment variants, Windows branch."""

from __future__ import annotations

import os
import signal
import subprocess
import time
from collections.abc import Callable
from pathlib import Path
from typing import Any

import pytest

from conftest import write_hook
from document_repo import commit as commit_mod
from document_repo import gitrun
from document_repo.gitrun import GitError, GitTimeout, run_git, stream_git

#: Identity for real commits, given through ``config=`` so the parameter is exercised too.
IDENTITY = {"user.name": "test", "user.email": "test@example.com", "commit.gpgsign": "false"}
#: ``git hash-object --stdin`` of nothing.
EMPTY_BLOB = "e69de29bb2d1d6434b8b29ae775ad8c2e48c5391"

#: A file name that is also a glob matching ``a.py``. Not ``*.py``: ``*`` cannot be in a Windows
#: file name, and ``[`` can, so the literal-versus-glob tests run on every OS.
ODD = "[a].py"
ODD_B = ODD.encode()

#: The shell word a hook script uses for the pid of the child it just started in the background.
#: Git for Windows runs hooks under its MSYS ``sh``, whose ``$!`` is an MSYS pid; the Windows pid,
#: the one ``taskkill`` and :func:`_alive` know, is in ``/proc/<pid>/winpid``.
CHILD_PID = "$(cat /proc/$!/winpid)" if os.name == "nt" else "$!"


@pytest.fixture(autouse=True)
def _isolated_git(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("GIT_CONFIG_GLOBAL", os.devnull)
    monkeypatch.setenv("GIT_CONFIG_NOSYSTEM", "1")
    for name in ("GIT_LITERAL_PATHSPECS", "GIT_NOGLOB_PATHSPECS", "GIT_GLOB_PATHSPECS"):
        monkeypatch.delenv(name, raising=False)


@pytest.fixture
def repo(make_repo: Callable[[dict[str, str | bytes]], Path]) -> Path:
    return make_repo({"a.py": "x = 1\n", ODD: "odd name\n"})


def _hook(repo: Path, name: str, body: str) -> None:
    write_hook(repo / ".git" / "hooks" / name, "#!/bin/sh\n" + body)


def _child_hook(repo: Path, name: str, pidfile: Path) -> None:
    """A hook that starts a long-lived child, records its pid, then sleeps itself."""
    _hook(repo, name, f"sleep 60 &\necho {CHILD_PID} > '{pidfile.as_posix()}'\nsleep 60\n")


def _alive(pid: int) -> bool:
    if os.name == "nt":
        return _alive_windows(pid)
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return False
    except PermissionError:  # pragma: no cover - a reused pid owned by someone else
        return True
    stat = Path(f"/proc/{pid}/stat")
    try:  # a zombie no one has reaped yet is dead for this purpose
        return stat.read_text(encoding="utf-8").rsplit(")", 1)[1].split()[0] != "Z"
    except (OSError, IndexError):  # pragma: no cover - no procfs, or it just went away
        return True


def _alive_windows(pid: int) -> bool:  # pragma: no cover - Windows only
    """Ask Windows without touching the process: ``os.kill(pid, 0)`` there would terminate it."""
    import ctypes

    kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)  # type: ignore[attr-defined]
    kernel32.OpenProcess.restype = ctypes.c_void_p
    synchronize, query_limited = 0x00100000, 0x1000
    handle = kernel32.OpenProcess(synchronize | query_limited, False, pid)
    if not handle:
        return False  # no such process (a pid that is gone, or never was)
    try:
        return bool(kernel32.WaitForSingleObject(ctypes.c_void_p(handle), 0) == 0x102)  # timeout
    finally:
        kernel32.CloseHandle(ctypes.c_void_p(handle))


def _dies(pid: int, within: float = 5.0) -> bool:
    deadline = time.monotonic() + within
    while time.monotonic() < deadline:
        if not _alive(pid):
            return True
        time.sleep(0.05)
    return False


def _pid(pidfile: Path, within: float = 5.0) -> int:
    deadline = time.monotonic() + within
    while time.monotonic() < deadline:
        text = pidfile.read_text(encoding="utf-8").strip() if pidfile.exists() else ""
        if text:
            return int(text)
        time.sleep(0.02)
    raise AssertionError(f"the hook never wrote {pidfile}")


# --- run_git: results ------------------------------------------------------------------------


def test_returns_output_as_bytes(repo: Path) -> None:
    proc = run_git(repo, "rev-parse", "--show-toplevel")
    assert proc.returncode == 0
    assert isinstance(proc.stdout, bytes)
    assert Path(proc.stdout.decode().strip()).resolve() == repo.resolve()


def test_non_zero_exit_returns_result(repo: Path) -> None:
    proc = run_git(repo, "rev-parse", "--verify", "--quiet", "no-such-ref")
    assert proc.returncode != 0
    assert proc.stdout == b""


def test_check_raises_git_error_naming_subcommand(repo: Path) -> None:
    with pytest.raises(GitError, match=r"git rev-parse failed with exit \d+: ") as info:
        run_git(repo, "rev-parse", "--verify", "no-such-ref", check=True)
    assert not isinstance(info.value, GitTimeout)


def test_check_passes_through_success(repo: Path) -> None:
    assert run_git(repo, "status", "--porcelain", check=True).returncode == 0


def test_stdin_is_null_device_without_input(repo: Path) -> None:
    proc = run_git(repo, "hash-object", "--stdin")
    assert proc.stdout.decode().strip() == EMPTY_BLOB


def test_input_is_written_to_stdin(repo: Path) -> None:
    proc = run_git(repo, "hash-object", "--stdin", input=b"x = 1\n")
    blob = run_git(repo, "rev-parse", "HEAD:a.py").stdout
    assert proc.stdout == blob


def test_timeout_must_be_positive(repo: Path) -> None:
    with pytest.raises(ValueError, match="positive"):
        run_git(repo, "status", timeout=0)


def test_default_timeout_is_read_at_call_time(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(gitrun, "READ_TIMEOUT", 7)
    assert gitrun._limit(None) == 7
    assert gitrun._limit(3) == 3


def test_constants() -> None:
    assert gitrun.READ_TIMEOUT == 60
    assert gitrun.COMMIT_TIMEOUT == 300


def test_git_error_is_shared_with_commit() -> None:
    assert commit_mod.GitError is GitError
    assert commit_mod.GitTimeout is GitTimeout
    assert issubclass(GitTimeout, GitError)


def test_timeout_message() -> None:
    exc = GitTimeout("commit", 1.5)
    assert str(exc) == "git commit timed out after 1.5s"
    assert (exc.subcommand, exc.timeout) == ("commit", 1.5)


@pytest.mark.parametrize(
    ("args", "expected"),
    [
        (("rev-parse", "HEAD"), "rev-parse"),
        (("--literal-pathspecs", "diff", "-U0"), "diff"),
        (("--version",), "git"),
        ((), "git"),
    ],
)
def test_subcommand(args: tuple[str, ...], expected: str) -> None:
    assert gitrun.subcommand(args) == expected


# --- run_git: timeouts and the tree kill ---------------------------------------------------


def test_hook_past_timeout_raises_and_kills_its_child(repo: Path, tmp_path: Path) -> None:
    pidfile = tmp_path / "child.pid"
    _child_hook(repo, "pre-commit", pidfile)
    head = run_git(repo, "rev-parse", "HEAD").stdout
    started = time.monotonic()
    with pytest.raises(GitTimeout, match=r"^git commit timed out after 1s$"):
        run_git(repo, "commit", "--allow-empty", "-m", "x", config=IDENTITY, timeout=1)
    assert time.monotonic() - started < 1 + gitrun._REAP_GRACE
    assert _dies(_pid(pidfile)), "the hook's child outlived the timeout"
    assert run_git(repo, "rev-parse", "HEAD").stdout == head


def test_patched_commit_timeout_applies(
    repo: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(gitrun, "COMMIT_TIMEOUT", 1)
    _hook(repo, "pre-commit", "sleep 60\n")
    with pytest.raises(GitTimeout, match="git commit"):
        run_git(
            repo,
            "commit",
            "--allow-empty",
            "-m",
            "x",
            config=IDENTITY,
            timeout=gitrun.COMMIT_TIMEOUT,
        )


def test_grandchild_holding_stdout_cannot_stall_the_runner(repo: Path, tmp_path: Path) -> None:
    """git exits at once, but a hook's background child keeps stdout open: still a timeout."""
    pidfile = tmp_path / "child.pid"
    _hook(repo, "pre-commit", f"sleep 60 &\necho {CHILD_PID} > '{pidfile.as_posix()}'\n")
    with pytest.raises(GitTimeout):
        run_git(repo, "commit", "--allow-empty", "-m", "x", config=IDENTITY, timeout=1)
    assert _dies(_pid(pidfile))


def test_keyboard_interrupt_kills_the_tree(
    repo: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    pidfile = tmp_path / "child.pid"
    _child_hook(repo, "pre-commit", pidfile)
    started: list[subprocess.Popen[bytes]] = []
    real_popen = gitrun._popen

    def popen(argv: list[str], **kwargs: Any) -> subprocess.Popen[bytes]:
        proc = real_popen(argv, **kwargs)
        started.append(proc)
        real_communicate = proc.communicate

        def communicate(input: bytes | None = None, timeout: float | None = None) -> Any:
            if timeout == 30:  # the run itself; _reap's grace call goes through
                _pid(pidfile)
                raise KeyboardInterrupt
            return real_communicate(input, timeout)

        proc.communicate = communicate  # type: ignore[method-assign]
        return proc

    monkeypatch.setattr(gitrun, "_popen", popen)
    with pytest.raises(KeyboardInterrupt):
        run_git(repo, "commit", "--allow-empty", "-m", "x", config=IDENTITY, timeout=30)
    assert _dies(_pid(pidfile))
    assert started[0].returncode is not None


# --- run_git: environment variants -----------------------------------------------------------


class Spy:
    """Records what ``_popen`` was given, then starts the process for real."""

    def __init__(self, monkeypatch: pytest.MonkeyPatch) -> None:
        self.calls: list[tuple[list[str], dict[str, Any]]] = []
        real = gitrun._popen

        def popen(argv: list[str], **kwargs: Any) -> subprocess.Popen[bytes]:
            self.calls.append((list(argv), dict(kwargs)))
            return real(argv, **kwargs)

        monkeypatch.setattr(gitrun, "_popen", popen)

    @property
    def argv(self) -> list[str]:
        return self.calls[-1][0]

    @property
    def env(self) -> dict[str, str]:
        env: dict[str, str] = self.calls[-1][1]["env"]
        return env


def test_defaults(repo: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("GIT_GLOB_PATHSPECS", "1")
    spy = Spy(monkeypatch)
    run_git(repo, "status")
    assert spy.argv == ["git", "-C", str(repo), "status"]
    assert spy.calls[-1][1]["stdin"] is subprocess.DEVNULL
    assert spy.env["GIT_TERMINAL_PROMPT"] == "0"
    assert spy.env["GIT_GLOB_PATHSPECS"] == "1"  # inherited unless stripped
    assert "GIT_LITERAL_PATHSPECS" not in spy.env


def test_terminal_prompt_overrides_the_caller(repo: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("GIT_TERMINAL_PROMPT", "1")
    spy = Spy(monkeypatch)
    run_git(repo, "status", extra_env={"GIT_TERMINAL_PROMPT": "1"})
    assert spy.env["GIT_TERMINAL_PROMPT"] == "0"


def test_input_uses_a_pipe(repo: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    spy = Spy(monkeypatch)
    run_git(repo, "hash-object", "--stdin", input=b"")
    assert spy.calls[-1][1]["stdin"] is subprocess.PIPE


def test_optional_locks_off(repo: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    spy = Spy(monkeypatch)
    run_git(repo, "status", optional_locks=False)
    assert spy.argv == ["git", "--no-optional-locks", "-C", str(repo), "status"]


def test_config_pairs(repo: Path, monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    spy = Spy(monkeypatch)
    hooks = tmp_path / "no-hooks"
    proc = run_git(
        repo,
        "config",
        "--get",
        "core.hooksPath",
        optional_locks=False,
        config={"core.hooksPath": str(hooks), "x.y": "z"},
    )
    assert spy.argv[:7] == [
        "git",
        "--no-optional-locks",
        "-c",
        f"core.hooksPath={hooks}",
        "-c",
        "x.y=z",
        "-C",
    ]
    assert proc.stdout.decode().strip() == str(hooks)


def test_config_hooks_path_turns_hooks_off(repo: Path, tmp_path: Path) -> None:
    marker = tmp_path / "ran"
    _hook(repo, "pre-commit", f"touch '{marker.as_posix()}'\n")
    # Precondition: without the setting the hook runs, so its absence below means something.
    run_git(repo, "commit", "--allow-empty", "-m", "x", config=IDENTITY, check=True)
    assert marker.exists(), "the hook never ran"
    marker.unlink()
    empty = tmp_path / "empty-hooks"
    empty.mkdir()
    run_git(
        repo,
        "commit",
        "--allow-empty",
        "-m",
        "x",
        config={**IDENTITY, "core.hooksPath": str(empty)},
        check=True,
    )
    assert not marker.exists()


def test_extra_env(repo: Path, monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    spy = Spy(monkeypatch)
    index = tmp_path / "index"
    run_git(repo, "read-tree", "HEAD", extra_env={"GIT_INDEX_FILE": str(index)}, check=True)
    assert spy.env["GIT_INDEX_FILE"] == str(index)
    assert index.exists()


def test_literal_pathspecs(repo: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    spy = Spy(monkeypatch)
    glob = run_git(repo, "ls-files", "--", ODD).stdout.split()
    literal = run_git(repo, "ls-files", "--", ODD, literal_pathspecs=True).stdout.split()
    assert sorted(glob) == [ODD_B, b"a.py"]
    assert literal == [ODD_B]
    assert spy.env["GIT_LITERAL_PATHSPECS"] == "1"


def test_strip_pathspec_env(repo: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("GIT_LITERAL_PATHSPECS", "1")
    monkeypatch.setenv("GIT_NOGLOB_PATHSPECS", "1")
    monkeypatch.setenv("GIT_GLOB_PATHSPECS", "1")
    spy = Spy(monkeypatch)
    proc = run_git(repo, "ls-files", "--", ":(glob)*.py", strip_pathspec_env=True)
    assert sorted(proc.stdout.split()) == [ODD_B, b"a.py"]
    for name in ("GIT_LITERAL_PATHSPECS", "GIT_NOGLOB_PATHSPECS", "GIT_GLOB_PATHSPECS"):
        assert name not in spy.env


def test_strip_then_literal(repo: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("GIT_GLOB_PATHSPECS", "1")
    spy = Spy(monkeypatch)
    run_git(repo, "ls-files", literal_pathspecs=True, strip_pathspec_env=True)
    assert spy.env["GIT_LITERAL_PATHSPECS"] == "1"
    assert "GIT_GLOB_PATHSPECS" not in spy.env


def test_own_process_group_on_posix(repo: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(gitrun, "_is_windows", lambda: False)
    seen: dict[str, Any] = {}
    real = subprocess.Popen

    def popen(argv: list[str], **kwargs: Any) -> subprocess.Popen[bytes]:
        seen.update(kwargs)
        return real(argv, **kwargs)

    monkeypatch.setattr(gitrun.subprocess, "Popen", popen)
    run_git(repo, "status")
    assert seen["start_new_session"] is True
    assert "creationflags" not in seen


# --- stream_git ------------------------------------------------------------------------------


def test_stream_reads_output(repo: Path) -> None:
    with stream_git(repo, "ls-files", "-z", optional_locks=False) as git:
        data = git.stdout.read()
    assert sorted(p for p in data.split(b"\0") if p) == [ODD_B, b"a.py"]
    assert git.returncode == 0
    assert git.stderr == b""


def test_stream_non_zero_exit_keeps_stderr(repo: Path) -> None:
    with stream_git(repo, "cat-file", "blob", "HEAD:missing.py") as git:
        assert git.stdout.read() == b""
    assert git.returncode not in (0, None)
    assert b"missing.py" in git.stderr


def test_stream_stdin_is_null_device(repo: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    spy = Spy(monkeypatch)
    with stream_git(repo, "hash-object", "--stdin") as git:
        assert git.stdout.read().decode().strip() == EMPTY_BLOB
    assert spy.calls[-1][1]["stdin"] is subprocess.DEVNULL


def test_stream_environment_variants(repo: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("GIT_GLOB_PATHSPECS", "1")
    spy = Spy(monkeypatch)
    with stream_git(
        repo,
        "ls-files",
        "-z",
        "--",
        ODD,
        literal_pathspecs=True,
        strip_pathspec_env=True,
        optional_locks=False,
        config={"x.y": "z"},
        extra_env={"X_TEST": "1"},
    ) as git:
        assert git.stdout.read() == ODD_B + b"\0"
    assert spy.argv[:5] == ["git", "--no-optional-locks", "-c", "x.y=z", "-C"]
    assert spy.env["GIT_LITERAL_PATHSPECS"] == "1"
    assert "GIT_GLOB_PATHSPECS" not in spy.env
    assert spy.env["X_TEST"] == "1"
    assert spy.env["GIT_TERMINAL_PROMPT"] == "0"


def test_stream_left_unread_still_ends(repo: Path) -> None:
    with stream_git(repo, "log", "--format=%H") as git:
        pass
    assert git.returncode is not None


def test_stream_timeout_raises_and_kills_the_tree(repo: Path, tmp_path: Path) -> None:
    pidfile = tmp_path / "child.pid"
    _child_hook(repo, "pre-commit", pidfile)
    with pytest.raises(GitTimeout, match="git commit timed out after 1s"):
        with stream_git(
            repo, "commit", "--allow-empty", "-m", "x", config=IDENTITY, timeout=1
        ) as git:
            assert git.stdout.read() == b""  # EOF once the watchdog killed the tree
    assert _dies(_pid(pidfile))


def test_stream_timeout_during_wait(repo: Path, tmp_path: Path) -> None:
    """The body leaves at once; git is still in the hook, so the wait meets the deadline."""
    _hook(repo, "pre-commit", "sleep 60\n")
    with pytest.raises(GitTimeout):
        with stream_git(repo, "commit", "--allow-empty", "-m", "x", config=IDENTITY, timeout=1):
            pass


def test_stream_timeout_wins_over_the_body_error(repo: Path) -> None:
    _hook(repo, "pre-commit", "sleep 60\n")
    with pytest.raises(GitTimeout) as info:
        with stream_git(
            repo, "commit", "--allow-empty", "-m", "x", config=IDENTITY, timeout=1
        ) as git:
            git.stdout.read()
            raise ValueError("cut-short output")
    assert isinstance(info.value.__cause__, ValueError)


def test_stream_body_error_propagates(repo: Path) -> None:
    with pytest.raises(ValueError, match="parse"):
        with stream_git(repo, "log", "--format=%H") as git:
            raise ValueError("parse")
    assert git.returncode is None


def test_stream_keyboard_interrupt_kills_the_tree(repo: Path, tmp_path: Path) -> None:
    pidfile = tmp_path / "child.pid"
    _child_hook(repo, "pre-commit", pidfile)
    with pytest.raises(KeyboardInterrupt):
        with stream_git(repo, "commit", "--allow-empty", "-m", "x", config=IDENTITY, timeout=30):
            _pid(pidfile)
            raise KeyboardInterrupt
    assert _dies(_pid(pidfile))


def test_stream_generator_closed_early_kills_the_tree(repo: Path, tmp_path: Path) -> None:
    pidfile = tmp_path / "child.pid"
    _child_hook(repo, "pre-commit", pidfile)

    def lines() -> Any:
        with stream_git(
            repo, "commit", "--allow-empty", "-m", "x", config=IDENTITY, timeout=30
        ) as git:
            yield "first"
            yield from git.stdout

    gen = lines()
    assert next(gen) == "first"
    _pid(pidfile)
    started = time.monotonic()
    gen.close()
    assert time.monotonic() - started < 10
    assert _dies(_pid(pidfile))


def test_stream_interrupt_while_waiting_kills(repo: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    killed: list[int] = []
    real_kill = gitrun._kill_tree

    def kill(proc: subprocess.Popen[bytes]) -> None:
        killed.append(proc.pid)
        real_kill(proc)

    real_popen = gitrun._popen

    def popen(argv: list[str], **kwargs: Any) -> subprocess.Popen[bytes]:
        proc = real_popen(argv, **kwargs)
        real_wait = proc.wait

        def wait(timeout: float | None = None) -> int:
            if timeout is None and not killed:
                raise KeyboardInterrupt
            return real_wait(timeout)

        proc.wait = wait  # type: ignore[method-assign]
        return proc

    monkeypatch.setattr(gitrun, "_kill_tree", kill)
    monkeypatch.setattr(gitrun, "_popen", popen)
    with pytest.raises(KeyboardInterrupt):
        with stream_git(repo, "status"):
            pass
    assert killed


def test_stream_finished_before_deadline_is_not_a_timeout(
    repo: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The watchdog fires after git exited but before it was collected: not a timeout."""
    fired: list[Callable[[], None]] = []

    class Timer:
        daemon = False

        def __init__(self, interval: float, fn: Callable[[], None]) -> None:
            fired.append(fn)

        def start(self) -> None:
            pass

        def cancel(self) -> None:
            pass

    monkeypatch.setattr(gitrun.threading, "Timer", Timer)
    procs: list[subprocess.Popen[bytes]] = []
    real_popen = gitrun._popen

    def popen(argv: list[str], **kwargs: Any) -> subprocess.Popen[bytes]:
        procs.append(real_popen(argv, **kwargs))
        return procs[-1]

    monkeypatch.setattr(gitrun, "_popen", popen)
    with stream_git(repo, "rev-parse", "HEAD") as git:
        git.stdout.read()
        procs[0].wait()
        fired[0]()  # the watchdog's poll sees an exit code: nothing is recorded
        assert not git._timed_out.is_set()
    assert git.returncode == 0


def test_stream_watchdog_on_running_git_sets_timeout(
    repo: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A watchdog that fires while git still runs makes the block raise ``GitTimeout``."""
    _hook(repo, "pre-commit", "sleep 60\n")  # git is certainly still running when it fires
    fired: list[Callable[[], None]] = []

    class Timer:
        daemon = False

        def __init__(self, interval: float, fn: Callable[[], None]) -> None:
            fired.append(fn)

        def start(self) -> None:
            fn = fired[0]
            fn()

        def cancel(self) -> None:
            pass

    monkeypatch.setattr(gitrun.threading, "Timer", Timer)
    with pytest.raises(GitTimeout, match="git commit"):
        with stream_git(
            repo, "commit", "--allow-empty", "-m", "x", config=IDENTITY, timeout=30
        ) as git:
            git.stdout.read()


# --- the kill, branch by branch --------------------------------------------------------------


class FakeProc:
    pid = 4242

    def __init__(self) -> None:
        self.killed = 0

    def kill(self) -> None:
        self.killed += 1


def test_windows_starts_a_new_process_group(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(gitrun, "_is_windows", lambda: True)
    monkeypatch.setattr(gitrun, "_windows_jobs", lambda: None)  # no job API: as before
    seen: dict[str, Any] = {}

    def popen(argv: list[str], **kwargs: Any) -> str:
        seen.update(kwargs)
        return "proc"

    monkeypatch.setattr(gitrun.subprocess, "Popen", popen)
    assert gitrun._popen(["git", "status"], creationflags=0x8) == "proc"  # type: ignore[comparison-overlap]
    assert seen["creationflags"] == 0x8 | gitrun._CREATE_NEW_PROCESS_GROUP
    assert "start_new_session" not in seen
    assert gitrun._CREATE_NEW_PROCESS_GROUP == getattr(
        subprocess, "CREATE_NEW_PROCESS_GROUP", 0x200
    )


class FakeJobs:
    """The job-object API of ``gitrun._WindowsJobs``, recorded instead of called."""

    def __init__(self, *, create: bool = True, assign: bool = True, resume: bool = True,
                 terminate: bool = True) -> None:  # fmt: skip
        self.ok = {"create": create, "assign": assign, "resume": resume, "terminate": terminate}
        self.calls: list[tuple[str, int]] = []

    def create(self) -> int | None:
        self.calls.append(("create", 0))
        return 77 if self.ok["create"] else None

    def assign(self, job: int, process: int) -> bool:
        self.calls.append(("assign", process))
        return self.ok["assign"]

    def resume(self, process: int) -> bool:
        self.calls.append(("resume", process))
        return self.ok["resume"]

    def terminate(self, job: int) -> bool:
        self.calls.append(("terminate", job))
        return self.ok["terminate"]

    def close(self, job: int) -> None:
        self.calls.append(("close", job))


class FakeSuspended(FakeProc):
    """A ``Popen`` as ``_popen`` sees it on Windows: a process handle and ``args``."""

    _handle = 5150
    args = ["git", "status"]


def _windows_with(monkeypatch: pytest.MonkeyPatch, jobs: FakeJobs) -> dict[str, Any]:
    monkeypatch.setattr(gitrun, "_is_windows", lambda: True)
    monkeypatch.setattr(gitrun, "_windows_jobs", lambda: jobs)
    seen: dict[str, Any] = {}

    def popen(argv: list[str], **kwargs: Any) -> FakeSuspended:
        seen.update(kwargs)
        seen["proc"] = FakeSuspended()
        return seen["proc"]

    monkeypatch.setattr(gitrun.subprocess, "Popen", popen)
    return seen


def test_windows_git_starts_suspended_then_joins_its_job(monkeypatch: pytest.MonkeyPatch) -> None:
    jobs = FakeJobs()
    seen = _windows_with(monkeypatch, jobs)
    proc = gitrun._popen(["git", "status"], creationflags=0x8)
    flags = 0x8 | gitrun._CREATE_NEW_PROCESS_GROUP | gitrun._CREATE_SUSPENDED
    assert seen["creationflags"] == flags
    # Joined before it runs: nothing it starts can be outside the job.
    assert jobs.calls == [("create", 0), ("assign", 5150), ("resume", 5150)]
    assert getattr(proc, gitrun._JOB_ATTR) == 77
    gitrun._kill_tree(proc)  # type: ignore[arg-type]
    assert jobs.calls[-1] == ("terminate", 77) and proc.killed == 0
    del proc, seen["proc"]
    assert jobs.calls[-1] == ("close", 77), "the job handle is closed with the process"


@pytest.mark.parametrize("failure", ["create", "assign"])
def test_windows_git_without_a_job_still_runs_and_taskkill_kills(
    monkeypatch: pytest.MonkeyPatch, failure: str
) -> None:
    jobs = FakeJobs(**{failure: False})
    _windows_with(monkeypatch, jobs)
    ran: list[list[str]] = []

    def run(argv: list[str], **kwargs: Any) -> subprocess.CompletedProcess[bytes]:
        ran.append(argv)
        return subprocess.CompletedProcess(argv, 0, b"", b"")

    monkeypatch.setattr(gitrun.subprocess, "run", run)
    proc = gitrun._popen(["git", "status"])
    assert ("resume", 5150) in jobs.calls
    assert ("close", 77) in jobs.calls if failure == "assign" else ("close", 77) not in jobs.calls
    assert not hasattr(proc, gitrun._JOB_ATTR)
    gitrun._kill_tree(proc)  # type: ignore[arg-type]
    assert ran == [["taskkill", "/F", "/T", "/PID", "4242"]]
    assert ("terminate", 77) not in jobs.calls


@pytest.mark.parametrize("has_job", [True, False])
def test_windows_git_that_cannot_resume_is_killed_not_left_suspended(
    monkeypatch: pytest.MonkeyPatch, has_job: bool
) -> None:
    jobs = FakeJobs(resume=False, create=has_job)
    seen = _windows_with(monkeypatch, jobs)
    with pytest.raises(OSError, match="could not resume"):
        gitrun._popen(["git", "status"])
    assert seen["proc"].killed == 1
    assert (jobs.calls[-1] == ("close", 77)) is has_job


def test_windows_failed_job_termination_falls_back_to_taskkill(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    jobs = FakeJobs(terminate=False)
    _windows_with(monkeypatch, jobs)
    ran: list[list[str]] = []

    def run(argv: list[str], **kwargs: Any) -> subprocess.CompletedProcess[bytes]:
        ran.append(argv)
        return subprocess.CompletedProcess(argv, 0, b"", b"")

    monkeypatch.setattr(gitrun.subprocess, "run", run)
    proc = gitrun._popen(["git", "status"])
    gitrun._kill_tree(proc)  # type: ignore[arg-type]
    assert ("terminate", 77) in jobs.calls
    assert ran == [["taskkill", "/F", "/T", "/PID", "4242"]]


def test_the_job_api_exists_exactly_on_windows(monkeypatch: pytest.MonkeyPatch) -> None:
    gitrun._windows_jobs.cache_clear()
    try:
        assert (gitrun._windows_jobs() is not None) == (os.name == "nt")
        monkeypatch.setattr(gitrun, "_is_windows", lambda: True)
        gitrun._windows_jobs.cache_clear()
        # Asked to be Windows where ctypes has no WinDLL: no API, and git is not suspended.
        assert (gitrun._windows_jobs() is None) == (os.name != "nt")
    finally:
        gitrun._windows_jobs.cache_clear()


def test_windows_kill_uses_taskkill(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(gitrun, "_is_windows", lambda: True)
    ran: list[list[str]] = []

    def run(argv: list[str], **kwargs: Any) -> subprocess.CompletedProcess[bytes]:
        ran.append(argv)
        assert kwargs["timeout"] == gitrun._TASKKILL_TIMEOUT
        return subprocess.CompletedProcess(argv, 0, b"", b"")

    monkeypatch.setattr(gitrun.subprocess, "run", run)
    proc = FakeProc()
    gitrun._kill_tree(proc)  # type: ignore[arg-type]
    assert ran == [["taskkill", "/F", "/T", "/PID", "4242"]]
    assert proc.killed == 0


@pytest.mark.parametrize("failure", ["exit", "missing", "hang"])
def test_windows_kill_falls_back_to_popen_kill(
    monkeypatch: pytest.MonkeyPatch, failure: str
) -> None:
    monkeypatch.setattr(gitrun, "_is_windows", lambda: True)

    def run(argv: list[str], **kwargs: Any) -> subprocess.CompletedProcess[bytes]:
        if failure == "missing":
            raise FileNotFoundError("taskkill")
        if failure == "hang":
            raise subprocess.TimeoutExpired(argv, kwargs["timeout"])
        return subprocess.CompletedProcess(argv, 128, b"", b"not found")

    monkeypatch.setattr(gitrun.subprocess, "run", run)
    proc = FakeProc()
    gitrun._kill_tree(proc)  # type: ignore[arg-type]
    assert proc.killed == 1


def _posix_branch(monkeypatch: pytest.MonkeyPatch) -> None:
    """Select the POSIX kill branch on any OS. Windows has no ``signal.SIGKILL``; give it the
    POSIX value so the branch can be read there too (``os.killpg`` is patched by each test)."""
    monkeypatch.setattr(gitrun, "_is_windows", lambda: False)
    monkeypatch.setattr(gitrun.signal, "SIGKILL", getattr(signal, "SIGKILL", 9), raising=False)


def test_posix_kill_signals_the_group(monkeypatch: pytest.MonkeyPatch) -> None:
    _posix_branch(monkeypatch)
    sent: list[tuple[int, int]] = []
    monkeypatch.setattr(
        gitrun.os, "killpg", lambda pgid, sig: sent.append((pgid, sig)), raising=False
    )
    proc = FakeProc()
    gitrun._kill_tree(proc)  # type: ignore[arg-type]
    assert sent == [(4242, gitrun.signal.SIGKILL)]
    assert proc.killed == 0


def test_posix_kill_of_a_gone_group_is_quiet(monkeypatch: pytest.MonkeyPatch) -> None:
    _posix_branch(monkeypatch)

    def killpg(pgid: int, sig: int) -> None:
        raise ProcessLookupError

    monkeypatch.setattr(gitrun.os, "killpg", killpg, raising=False)
    proc = FakeProc()
    gitrun._kill_tree(proc)  # type: ignore[arg-type]
    assert proc.killed == 0


def test_posix_kill_falls_back_to_popen_kill(monkeypatch: pytest.MonkeyPatch) -> None:
    _posix_branch(monkeypatch)

    def killpg(pgid: int, sig: int) -> None:
        raise PermissionError

    monkeypatch.setattr(gitrun.os, "killpg", killpg, raising=False)
    proc = FakeProc()
    gitrun._kill_tree(proc)  # type: ignore[arg-type]
    assert proc.killed == 1


def test_last_resort_kill_error_is_quiet(monkeypatch: pytest.MonkeyPatch) -> None:
    _posix_branch(monkeypatch)

    def killpg(pgid: int, sig: int) -> None:
        raise PermissionError

    class Gone(FakeProc):
        def kill(self) -> None:
            raise OSError("gone")

    monkeypatch.setattr(gitrun.os, "killpg", killpg, raising=False)
    gitrun._kill_tree(Gone())  # type: ignore[arg-type]


# --- reaping ---------------------------------------------------------------------------------


def test_reap_abandons_a_held_pipe_and_kills_on_a_stuck_wait() -> None:
    class Pipe:
        def __init__(self, fail: bool) -> None:
            self.fail = fail
            self.closed = False

        def close(self) -> None:
            self.closed = True
            if self.fail:
                raise OSError("bad fd")

    class Stuck:
        def __init__(self) -> None:
            self.stdin = Pipe(fail=True)
            self.stdout = Pipe(fail=False)
            self.stderr = None
            self.killed = False

        def communicate(self, timeout: float) -> None:
            raise subprocess.TimeoutExpired("git", timeout)

        def wait(self, timeout: float) -> int:
            raise subprocess.TimeoutExpired("git", timeout)

        def kill(self) -> None:
            self.killed = True

    proc = Stuck()
    gitrun._reap(proc)  # type: ignore[arg-type]
    assert proc.stdin.closed and proc.stdout.closed
    assert proc.killed


def test_is_windows_follows_os_name(monkeypatch: pytest.MonkeyPatch) -> None:
    assert gitrun._is_windows() is (os.name == "nt")
    monkeypatch.setattr(gitrun.os, "name", "nt")
    assert gitrun._is_windows() is True
