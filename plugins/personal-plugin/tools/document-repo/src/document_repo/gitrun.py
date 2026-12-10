"""The one place document-repo starts git: a timeout on every call and a process-tree kill.

Commit hooks, GPG pinentry, LFS smudge filters and fsmonitor can each stall git with no end, and
a hook can start children that outlive git itself. Every git process therefore runs in its own
process group (POSIX: a new session; Windows: a new process group), and when the timeout passes,
or the caller is interrupted, the whole group is killed and ``GitTimeout`` is raised. A timed-out
process never yields a result: an empty ``ls-files`` from a killed git must not read as "no
files".

Two entry points:

- ``run_git`` runs git to completion and returns the ``CompletedProcess`` (bytes) for any exit
  code, so each caller keeps its own non-zero handling (``check=True`` raises ``GitError``).
- ``stream_git`` is a context manager for the callers that read git's stdout as it comes. The
  timeout bounds the whole ``with`` block, including the time the caller spends between reads.

The environment variants the call sites used before this module are parameters, never ad hoc
``env=`` dicts:

==========================  =========================================================
``literal_pathspecs=True``  ``GIT_LITERAL_PATHSPECS=1`` (what ``--literal-pathspecs``
                            sets inside git): a path is a file name, never magic or a
                            glob. Inherited by git processes a hook starts.
``strip_pathspec_env=True`` remove ``GIT_{LITERAL,NOGLOB,GLOB}_PATHSPECS`` the caller's
                            environment set, so pathspec magic works whatever it says.
``optional_locks=False``    ``--no-optional-locks``: a read must not rewrite the index
                            of a repository in use.
``config={k: v}``           ``-c k=v`` for each pair, e.g. ``core.hooksPath=<dir>``.
``extra_env={k: v}``        added to the environment, e.g. ``GIT_INDEX_FILE``.
==========================  =========================================================

Always: stdin is the null device unless ``input`` is given, ``GIT_TERMINAL_PROMPT=0`` (a
credential prompt fails instead of waiting), and git runs as ``git ... -C <top> <args>``.

Every process is started through ``_popen``, so a wrapper (Phase 6's process counter) or a test
can patch that one function to see every git process this module starts.
"""

from __future__ import annotations

import os
import signal
import subprocess
import tempfile
import threading
from collections.abc import Iterator, Mapping
from contextlib import contextmanager
from dataclasses import dataclass, field
from pathlib import Path
from typing import IO, Any

#: Seconds for a git command that only reads.
READ_TIMEOUT: float = 60
#: Seconds for ``git commit``: it runs hooks.
COMMIT_TIMEOUT: float = 300
#: Seconds to wait for a killed process to be reaped and its pipes to drain. A grandchild that
#: left the process group can hold a pipe open forever; it is abandoned after this.
_REAP_GRACE: float = 5
#: Seconds ``taskkill`` may take before ``Popen.kill`` is used instead.
_TASKKILL_TIMEOUT: float = 10

_PATHSPEC_ENV = ("GIT_LITERAL_PATHSPECS", "GIT_NOGLOB_PATHSPECS", "GIT_GLOB_PATHSPECS")

#: ``subprocess.CREATE_NEW_PROCESS_GROUP`` exists only on Windows; this is its value there.
_CREATE_NEW_PROCESS_GROUP = getattr(subprocess, "CREATE_NEW_PROCESS_GROUP", 0x00000200)


class GitError(RuntimeError):
    """A git command failed where it should not have.

    Defined here, not in ``commit``, because every module that runs git imports this one, and
    ``commit`` imports ``verify``: ``verify`` could not import an error from ``commit``. ``commit``
    re-exports it, so ``commit.GitError`` is this same class.

    ``subcommand`` names the git subcommand that failed (``"diff"``, ``"ls-tree"``), so the CLI
    can print one line that says which git call it was. ``None`` when the message is the only
    record; ``cli.git_failure`` then reads it from a leading ``git <word>`` in the message.
    """

    def __init__(self, message: str, subcommand: str | None = None) -> None:
        super().__init__(message)
        self.subcommand = subcommand


class GitTimeout(GitError):
    """A git process outlived its timeout; its whole process tree was killed."""

    def __init__(self, subcommand: str, timeout: float) -> None:
        super().__init__(f"git {subcommand} timed out after {timeout:g}s", subcommand)
        self.timeout = timeout


def _is_windows() -> bool:
    """Read at call time so tests can select the Windows branch on any platform."""
    return os.name == "nt"


def subcommand(args: tuple[str, ...] | list[str]) -> str:
    """The git subcommand in ``args``: the first argument that is not an option."""
    return next((a for a in args if not a.startswith("-")), "git")


def _limit(timeout: float | None) -> float:
    """``None`` means ``READ_TIMEOUT`` as it is now, so a test that patches it takes effect."""
    value = READ_TIMEOUT if timeout is None else timeout
    if value <= 0:
        raise ValueError(f"timeout must be positive, not {value}")
    return value


def _command(
    top: Path | str,
    args: tuple[str, ...],
    *,
    literal_pathspecs: bool,
    strip_pathspec_env: bool,
    optional_locks: bool,
    config: Mapping[str, str] | None,
    extra_env: Mapping[str, str] | None,
) -> tuple[list[str], dict[str, str]]:
    argv = ["git"]
    if not optional_locks:
        argv.append("--no-optional-locks")
    for key, value in (config or {}).items():
        argv += ["-c", f"{key}={value}"]
    argv += ["-C", str(top), *args]
    env = dict(os.environ)
    if strip_pathspec_env:
        for name in _PATHSPEC_ENV:
            env.pop(name, None)
    if literal_pathspecs:
        env["GIT_LITERAL_PATHSPECS"] = "1"
    env.update(extra_env or {})
    env["GIT_TERMINAL_PROMPT"] = "0"
    return argv, env


def _popen(argv: list[str], **kwargs: Any) -> subprocess.Popen[bytes]:
    """Start ``argv`` in a process group of its own. Every git process goes through here."""
    if _is_windows():
        kwargs["creationflags"] = kwargs.get("creationflags", 0) | _CREATE_NEW_PROCESS_GROUP
    else:
        kwargs["start_new_session"] = True
    return subprocess.Popen(argv, **kwargs)


def _kill_tree(proc: subprocess.Popen[bytes]) -> None:
    """Kill ``proc`` and every process it started that is still in its group.

    Safe to call more than once and after the process has exited.
    """
    if _is_windows():
        try:
            done = subprocess.run(
                ["taskkill", "/F", "/T", "/PID", str(proc.pid)],
                stdin=subprocess.DEVNULL,
                capture_output=True,
                timeout=_TASKKILL_TIMEOUT,
            )
            if done.returncode == 0:
                return
        except (OSError, subprocess.TimeoutExpired):
            pass
    else:
        # start_new_session made the process a session and group leader: its pgid is its pid.
        # The group outlives its leader while any member lives, so this also reaches a hook's
        # children after git itself has exited. Windows' os and signal have neither name, and
        # mypy checks this branch on Windows too, though _is_windows() never reaches it there.
        try:
            os.killpg(proc.pid, signal.SIGKILL)  # type: ignore[attr-defined,unused-ignore]
            return
        except ProcessLookupError:
            return  # the whole group is gone
        except OSError:
            pass
    try:
        proc.kill()  # the last resort: at least git itself
    except OSError:
        pass


def _reap(proc: subprocess.Popen[bytes]) -> None:
    """Collect a killed process and close its pipes, waiting no more than ``_REAP_GRACE``."""
    try:
        proc.communicate(timeout=_REAP_GRACE)
    except (subprocess.TimeoutExpired, ValueError, OSError):
        pass  # a survivor outside the group holds a pipe; abandon it
    for pipe in (proc.stdin, proc.stdout, proc.stderr):
        if pipe is not None:
            try:
                pipe.close()
            except OSError:
                pass
    try:
        proc.wait(timeout=_REAP_GRACE)
    except subprocess.TimeoutExpired:
        proc.kill()


def run_git(
    top: Path | str,
    *args: str,
    timeout: float | None = None,
    input: bytes | None = None,
    literal_pathspecs: bool = False,
    strip_pathspec_env: bool = False,
    optional_locks: bool = True,
    config: Mapping[str, str] | None = None,
    extra_env: Mapping[str, str] | None = None,
    check: bool = False,
) -> subprocess.CompletedProcess[bytes]:
    """Run ``git -C top args`` and return its result, whatever the exit code.

    ``timeout`` is in seconds; ``None`` means ``READ_TIMEOUT`` (read at call time). When git
    outlives it, its process tree is killed and ``GitTimeout`` is raised. Any other exception
    while waiting (``KeyboardInterrupt`` included) kills the tree too, then propagates.
    ``check=True`` raises ``GitError`` naming the subcommand on a non-zero exit.
    """
    limit = _limit(timeout)
    argv, env = _command(
        top,
        args,
        literal_pathspecs=literal_pathspecs,
        strip_pathspec_env=strip_pathspec_env,
        optional_locks=optional_locks,
        config=config,
        extra_env=extra_env,
    )
    proc = _popen(
        argv,
        stdin=subprocess.DEVNULL if input is None else subprocess.PIPE,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        env=env,
    )
    try:
        out, err = proc.communicate(input, timeout=limit)
    except subprocess.TimeoutExpired:
        _kill_tree(proc)
        _reap(proc)
        raise GitTimeout(subcommand(args), limit) from None
    except BaseException:
        _kill_tree(proc)
        _reap(proc)
        raise
    result = subprocess.CompletedProcess(argv, proc.returncode, out, err)
    if check and result.returncode != 0:
        why = err.decode("utf-8", "replace").strip()
        raise GitError(
            f"git {subcommand(args)} failed with exit {result.returncode}: {why}",
            subcommand(args),
        )
    return result


@dataclass
class GitStream:
    """A running git whose stdout the caller reads. ``returncode``/``stderr`` are set on exit."""

    args: list[str]
    stdout: IO[bytes]
    returncode: int | None = None
    stderr: bytes = b""
    _timed_out: threading.Event = field(default_factory=threading.Event, repr=False)


@contextmanager
def stream_git(
    top: Path | str,
    *args: str,
    timeout: float | None = None,
    literal_pathspecs: bool = False,
    strip_pathspec_env: bool = False,
    optional_locks: bool = True,
    config: Mapping[str, str] | None = None,
    extra_env: Mapping[str, str] | None = None,
) -> Iterator[GitStream]:
    """Run ``git -C top args`` and yield a ``GitStream`` whose ``stdout`` the caller reads.

    The timeout (``None``: ``READ_TIMEOUT`` at call time) bounds the whole ``with`` block. A
    watchdog kills the process tree when it passes; reads then see end-of-file, and leaving the
    block raises ``GitTimeout`` (chained to any exception the body raised meanwhile), never a
    result. Leaving the block normally closes stdout (a git still writing gets SIGPIPE) and waits
    for the exit code, still inside the timeout. ``KeyboardInterrupt``, ``GeneratorExit`` (a
    generator around the block closed early) or any other exception kills the tree, then
    propagates. stderr goes to a temporary file, so its size costs no memory until it is read.
    stdin is the null device.
    """
    limit = _limit(timeout)
    argv, env = _command(
        top,
        args,
        literal_pathspecs=literal_pathspecs,
        strip_pathspec_env=strip_pathspec_env,
        optional_locks=optional_locks,
        config=config,
        extra_env=extra_env,
    )
    with tempfile.TemporaryFile() as err:
        proc = _popen(argv, stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=err, env=env)
        assert proc.stdout is not None
        stream = GitStream(args=argv, stdout=proc.stdout)

        def expire() -> None:
            # An exit code here means git finished in time and is only not collected yet.
            if proc.poll() is None:
                stream._timed_out.set()
                _kill_tree(proc)

        watchdog = threading.Timer(limit, expire)
        watchdog.daemon = True
        watchdog.start()
        try:
            try:
                yield stream
            except Exception as exc:
                _kill_tree(proc)
                _reap(proc)
                if stream._timed_out.is_set():
                    raise GitTimeout(subcommand(args), limit) from exc
                raise
            except BaseException:
                _kill_tree(proc)
                _reap(proc)
                raise
            proc.stdout.close()
            try:
                # The watchdog still runs, so this wait ends by the deadline at the latest.
                code = proc.wait()
            except BaseException:
                _kill_tree(proc)
                _reap(proc)
                raise
        finally:
            watchdog.cancel()
        if stream._timed_out.is_set():
            _kill_tree(proc)  # stragglers of the group
            raise GitTimeout(subcommand(args), limit)
        stream.returncode = code
        err.seek(0)
        stream.stderr = err.read()
