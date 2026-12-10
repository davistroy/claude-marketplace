"""The run lock: ``begin`` takes it and creates the run branch, ``end`` releases it (D79).

A process ID cannot mark a run as alive, because each tool call is a new process. So the run
holds a lock file instead: ``<git common dir>/document-repo.lock``, created with
``O_CREAT | O_EXCL`` (plus ``O_NOFOLLOW`` where the platform has it), so two runs that start at
once cannot both get it. It sits in the git directory, not the work tree, so it never makes the
tree dirty, and it is shared by every worktree of the repository.

The lock holds JSON with :data:`LOCK_KEYS`: the run directory that owns it, the run branch, the
branch HEAD was on when the run began (``from``, null when HEAD was detached), the commit the run
branch starts at (``base``), the host, and when it was created (UTC).

Every git call here that writes a ref, the index or the work tree runs with ``core.hooksPath``
set to an empty temporary directory. A committed ``post-checkout`` or ``reference-transaction``
hook, reached through a ``core.hooksPath`` that points into the tracked tree (husky and the
like), would otherwise run code from the target before the owner has approved anything (SR-02).
It is a directory and not ``/dev/null`` because the tool also runs on Windows.

``begin`` and ``end`` refuse with :class:`SessionError` (exit 2) before they change anything.
Every subcommand that writes into the target (``build``, ``upsert-section``, ``commit``,
``keep-local``, ``restore``) and ``backstop`` take a ``--run-dir`` and call :func:`check_run`
before anything else touches the target, so a write happens only for the run that holds the lock
and only on its branch.
"""

from __future__ import annotations

import contextlib
import json
import os
import shutil
import socket
import tempfile
import uuid
from collections.abc import Iterator, Sequence
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from .gitrun import GitError, run_git, subcommand

#: The lock file's name, in the directory ``git rev-parse --git-common-dir`` names.
LOCK_FILE = "document-repo.lock"
#: The keys of the lock file's JSON object.
LOCK_KEYS = ("run_dir", "branch", "from", "base", "host", "created")
#: The keys ``begin`` prints: the lock's own keys, where it is, and the run it replaced.
BEGIN_KEYS = ("lock", *LOCK_KEYS, "took_over")
#: The keys ``end`` prints.
END_KEYS = ("lock", "run_dir", "branch", "base", "aborted", "switched_to", "branch_deleted")
#: The keys ``restore`` prints.
RESTORE_KEYS = ("source", "paths", "staged_only")
#: A lock file is a few hundred bytes; anything larger is not one this tool wrote.
_LOCK_MAX = 1 << 16
_TIME_FORMAT = "%Y-%m-%dT%H:%M:%SZ"


class SessionError(ValueError):
    """``begin`` or ``end`` refused: exit 2, and nothing was changed."""


def _host() -> str:
    return socket.gethostname()


def _now() -> datetime:
    return datetime.now(timezone.utc)


def _norm(path: Path | str) -> str:
    """A path as a comparable string: absolute, symlinks resolved, case folded where the OS does.

    ``realpath`` works on a path that no longer exists, so a deleted run directory still compares.
    """
    return os.path.normcase(os.path.realpath(path))


def _same_host(a: str, b: str) -> bool:
    # Host names are case-insensitive (RFC 4343); Windows reports them in upper case.
    return a.casefold() == b.casefold()


def age(created: object, now: datetime | None = None) -> str:
    """How long ago ``created`` (the lock's ISO time) was, as ``2d 3h``, ``3h 12m`` or ``45s``."""
    try:
        then = datetime.strptime(str(created), _TIME_FORMAT).replace(tzinfo=timezone.utc)
    except ValueError:
        return "unknown age"
    seconds = int(((now or _now()) - then).total_seconds())
    if seconds < 0:
        return "created in the future"
    days, rest = divmod(seconds, 86400)
    hours, rest = divmod(rest, 3600)
    minutes, secs = divmod(rest, 60)
    if days:
        return f"{days}d {hours}h"
    if hours:
        return f"{hours}h {minutes}m"
    if minutes:
        return f"{minutes}m {secs}s"
    return f"{secs}s"


@contextlib.contextmanager
def _hooks_off() -> Iterator[dict[str, str]]:
    """``config`` for ``run_git`` that runs no hook: ``core.hooksPath`` is an empty directory."""
    empty = tempfile.mkdtemp(prefix="document-repo-nohooks-")
    try:
        yield {"core.hooksPath": empty}
    finally:
        shutil.rmtree(empty, ignore_errors=True)


def _git(top: Path, *args: str, config: dict[str, str] | None = None) -> str:
    """Run git, raise ``GitError`` on a non-zero exit, return stdout as text."""
    proc = run_git(top, *args, config=config, optional_locks=config is not None)
    if proc.returncode != 0:
        why = proc.stderr.decode("utf-8", "replace").strip()
        raise GitError(f"git {' '.join(args)} failed: {why}", subcommand(args))
    return proc.stdout.decode("utf-8", "surrogateescape")


def _locate(repo: Path) -> tuple[Path, Path]:
    """``(top, lock path)`` for ``repo``, which must be the top level of a work tree.

    One git process answers both: ``--git-common-dir`` is relative to the directory git ran in,
    which is ``repo``, and the common dir is the same for every worktree of the repository.
    """
    if not repo.is_dir():
        raise SessionError(f"--repo is not a directory: {repo}")
    proc = run_git(repo, "rev-parse", "--show-toplevel", "--git-common-dir")
    lines = proc.stdout.decode("utf-8", "surrogateescape").splitlines()
    if proc.returncode != 0 or len(lines) != 2:
        raise SessionError(f"--repo must be the top level of a git work tree: {repo}")
    top = Path(lines[0])
    if not os.path.samefile(top, repo):
        raise SessionError(f"--repo must be the top level of a git work tree, not {repo}: {top}")
    return top, top / lines[1] / LOCK_FILE


def _open_flags(base: int) -> int:
    # O_NOFOLLOW (POSIX): a planted symlink at the lock path is refused, never followed.
    # O_BINARY (Windows): no newline translation.
    return base | getattr(os, "O_NOFOLLOW", 0) | getattr(os, "O_BINARY", 0)


def _read_raw(lock: Path) -> bytes | None:
    """The lock file's bytes, or None when there is none. ``SessionError`` when it is not a file."""
    try:
        fd = os.open(lock, _open_flags(os.O_RDONLY))
    except FileNotFoundError:
        return None
    except OSError as exc:  # ELOOP: a symlink where the lock should be
        raise SessionError(f"{lock} is not a lock file this tool wrote ({exc}): remove it by hand")
    with os.fdopen(fd, "rb") as handle:
        return handle.read(_LOCK_MAX + 1)


def _parse(lock: Path, raw: bytes) -> dict[str, Any]:
    try:
        record = json.loads(raw.decode("utf-8")) if len(raw) <= _LOCK_MAX else None
    except (UnicodeDecodeError, ValueError):
        record = None
    if (
        not isinstance(record, dict)
        or set(record) != set(LOCK_KEYS)
        or not all(isinstance(record[k], str) for k in LOCK_KEYS if k != "from")
        or not isinstance(record["from"], (str, type(None)))
    ):
        raise SessionError(
            f"{lock} is not a lock file this tool wrote: read it, and if no run is using "
            "the repository, remove it by hand"
        )
    return record


def _describe(lock: Path, record: dict[str, Any]) -> str:
    return (
        f"{lock} is held by run {record['run_dir']} on host {record['host']}, "
        f"created {record['created']} ({age(record['created'])} ago), branch {record['branch']}"
    )


def _create(lock: Path, record: dict[str, Any]) -> None:
    """Create ``lock`` holding ``record``; ``FileExistsError`` when another run got there first."""
    data = (json.dumps(record, indent=2, ensure_ascii=False) + "\n").encode(
        "utf-8", "surrogateescape"
    )
    fd = os.open(lock, _open_flags(os.O_CREAT | os.O_EXCL | os.O_WRONLY), 0o644)
    try:
        with os.fdopen(fd, "wb") as handle:
            handle.write(data)
            handle.flush()
            os.fsync(handle.fileno())
    except BaseException:
        with contextlib.suppress(OSError):
            os.unlink(lock)
        raise


def _claim(lock: Path, expected: bytes) -> None:
    """Remove ``lock`` only if it still holds ``expected``: the lock that was read and checked.

    Unlinking by name would remove whatever lock is there now, possibly one a third run created
    since. So the file is renamed aside first (atomic; of two runs renaming it, one gets
    ``FileNotFoundError``), its bytes are compared, and a lock that changed meanwhile is put back
    (with ``O_EXCL``: never over a newer one) and the call refuses.
    """
    aside = lock.with_name(f"{LOCK_FILE}.{uuid.uuid4().hex}.released")
    try:
        os.rename(lock, aside)
    except FileNotFoundError:
        raise SessionError(f"{lock} was removed by another run meanwhile: nothing was changed")
    try:
        moved = aside.read_bytes()
        if moved != expected:
            with contextlib.suppress(OSError):
                fd = os.open(lock, _open_flags(os.O_CREAT | os.O_EXCL | os.O_WRONLY), 0o644)
                with os.fdopen(fd, "wb") as handle:
                    handle.write(moved)
            raise SessionError(f"{lock} was replaced by another run meanwhile: nothing was changed")
    finally:
        with contextlib.suppress(OSError):
            os.unlink(aside)


def _branch_exists(top: Path, branch: str) -> bool:
    proc = run_git(top, "show-ref", "--verify", "--quiet", f"refs/heads/{branch}")
    if proc.returncode not in (0, 1):
        why = proc.stderr.decode("utf-8", "replace").strip()
        raise GitError(f"git show-ref failed: {why}", "show-ref")
    return proc.returncode == 0


def _head_branch(top: Path) -> str | None:
    """The branch HEAD is on (``main``, not ``refs/heads/main``), or None when it is detached."""
    proc = run_git(top, "symbolic-ref", "--quiet", "HEAD")
    if proc.returncode == 1:
        return None
    if proc.returncode != 0:
        why = proc.stderr.decode("utf-8", "replace").strip()
        raise GitError(f"git symbolic-ref HEAD failed: {why}", "symbolic-ref")
    ref = proc.stdout.decode("utf-8", "surrogateescape").strip()
    return ref.removeprefix("refs/heads/")


def _check_branch_name(top: Path, branch: str) -> None:
    # check-ref-format on the full ref, not --branch: --branch expands "@{-1}" to another name.
    if not branch.strip() or branch.startswith("-"):
        raise SessionError(f"--branch {branch!r} is not a branch name")
    if run_git(top, "check-ref-format", f"refs/heads/{branch}").returncode != 0:
        raise SessionError(f"--branch {branch!r} is not a valid branch name")


def check_run(repo: Path, run_dir: Path, base: str | None = None) -> dict[str, Any]:
    """Refuse (``SessionError``) unless the run ``run_dir`` holds ``repo``'s lock and HEAD is on
    the lock's branch. Every subcommand that writes into the target calls this first (D79).

    ``repo`` must be the top level of a work tree. Refuses when there is no lock (no ``begin``
    ran, or ``end`` already released it), when the lock names another run directory, when HEAD
    is detached or on another branch (``git symbolic-ref HEAD``: someone switched branches
    during the run), and, when ``base`` is given (``backstop --base``), when it is not exactly the
    lock's ``base``: the branch must be proved against the commit ``begin`` started it from, so
    the comparison is on the full commit id, never on a ref that could be made to name another.

    Costs two git processes per call (``rev-parse`` and ``symbolic-ref``), not one per file.
    Returns the lock record.
    """
    top, lock = _locate(repo)
    raw = _read_raw(lock)
    if raw is None:
        raise SessionError(
            f"no run lock at {lock}: run begin first (or the run already ended); nothing was "
            "changed"
        )
    held = _parse(lock, raw)
    if _norm(run_dir) != _norm(str(held["run_dir"])):
        raise SessionError(
            f"--run-dir {run_dir} does not hold the lock: {_describe(lock, held)}; nothing was "
            "changed"
        )
    on = _head_branch(top)
    if on != held["branch"]:
        where = "HEAD is detached" if on is None else f"HEAD is on branch {on}"
        raise SessionError(
            f"{where}, not on the run branch {held['branch']}: a branch was switched during the "
            "run. Switch back to the run branch, or end the run; nothing was changed"
        )
    if base is not None and base != held["base"]:
        raise SessionError(
            f"--base {base!r} is not this run's base {held['base']} (from the lock); nothing "
            "was checked"
        )
    return held


def begin(repo: Path, run_dir: Path, branch: str, take_over: Path | None = None) -> dict[str, Any]:
    """Take the run lock, write ``run_dir/base.txt`` and create ``branch`` with hooks off.

    Refuses (``SessionError``) when a lock exists (naming its run directory, host and age), the
    tree is not clean (``git status --porcelain -uall`` lists anything), ``branch`` exists, HEAD
    has no commit, or ``run_dir`` is not a directory. ``take_over`` replaces a lock that names
    that run directory, and only one created on this host: a run on another machine may be alive.

    Returns the :data:`BEGIN_KEYS` record. On any failure after the lock was created the lock is
    removed again, so a refusal leaves no lock behind.
    """
    top, lock = _locate(repo)
    if not run_dir.is_dir():
        raise SessionError(f"--run-dir is not a directory: {run_dir}")
    _check_branch_name(top, branch)
    took_over: str | None = None
    raw = _read_raw(lock)
    if raw is not None:
        held = _parse(lock, raw)
        took_over = str(held["run_dir"])
        if take_over is None:
            raise SessionError(
                f"{_describe(lock, held)}. End that run first (end --run-dir {held['run_dir']}), "
                f"or, if it is gone, take it over with --take-over {held['run_dir']}"
            )
        if _norm(take_over) != _norm(str(held["run_dir"])):
            raise SessionError(
                f"--take-over {take_over} does not name the lock's run: {_describe(lock, held)}"
            )
        if not _same_host(str(held["host"]), _host()):
            raise SessionError(
                f"--take-over refused: the lock was created on host {held['host']}, this is "
                f"{_host()}, and a run there may still be alive. {_describe(lock, held)}"
            )
    status = _git(top, "status", "--porcelain=v1", "-z", "-uall")
    if status:
        shown = ", ".join(entry[3:] for entry in status.split("\0")[:5] if entry)
        raise SessionError(f"the work tree is not clean ({shown}): commit or stash first")
    if _branch_exists(top, branch):
        raise SessionError(f"branch {branch} already exists")
    origin = _head_branch(top)
    proc = run_git(top, "rev-parse", "--verify", "--quiet", "HEAD^{commit}")
    if proc.returncode != 0:
        raise SessionError(f"HEAD in {top} names no commit (an empty repository?)")
    base = proc.stdout.decode().strip()
    if raw is not None:
        _claim(lock, raw)
    record = {
        "run_dir": os.path.realpath(run_dir),
        "branch": branch,
        "from": origin,
        "base": base,
        "host": _host(),
        "created": _now().strftime(_TIME_FORMAT),
    }
    try:
        _create(lock, record)
    except FileExistsError:
        # Another begin won the race between the check above and here.
        again = _read_raw(lock)
        detail = _describe(lock, _parse(lock, again)) if again is not None else f"{lock} exists"
        raise SessionError(f"{detail}: another run took the lock first") from None
    try:
        (run_dir / "base.txt").write_text(base + "\n", encoding="utf-8")
        with _hooks_off() as config:
            # From base, not HEAD: the branch starts where base.txt says even if HEAD moved.
            _git(top, "switch", "--no-track", "-c", branch, base, config=config)
    except BaseException:
        with contextlib.suppress(OSError):
            os.unlink(lock)
        raise
    return {"lock": str(lock), **record, "took_over": took_over}


def end(repo: Path, run_dir: Path, abort: bool = False) -> dict[str, Any]:
    """Release the lock ``run_dir`` holds; with ``abort``, also undo what ``begin`` did.

    Refuses (``SessionError``) when there is no lock or it belongs to another run directory.
    ``abort`` switches back to the branch the run began on (or to ``base``, detached, when it
    began detached), with hooks off, and deletes the run branch, but refuses, keeping the branch
    and the lock, when the branch has commits beyond ``base`` or the work tree is not clean. HEAD
    is switched back only when it is still on the run branch.

    Returns the :data:`END_KEYS` record.
    """
    top, lock = _locate(repo)
    raw = _read_raw(lock)
    if raw is None:
        raise SessionError(f"no run lock at {lock}: no run to end")
    held = _parse(lock, raw)
    if _norm(run_dir) != _norm(str(held["run_dir"])):
        raise SessionError(f"the lock belongs to another run: {_describe(lock, held)}")
    branch, base = str(held["branch"]), str(held["base"])
    switched_to: str | None = None
    deleted = False
    if abort:
        exists = _branch_exists(top, branch)
        tip = _git(top, "rev-parse", "--verify", f"refs/heads/{branch}").strip() if exists else ""
        if exists:
            ahead = int(_git(top, "rev-list", "--count", f"{base}..{tip}").strip() or "0")
            if ahead:
                raise SessionError(
                    f"branch {branch} has {ahead} commit(s) beyond base {base}: kept it and the "
                    f"lock. To keep the work, run end without --abort; nothing was changed"
                )
        status = _git(top, "status", "--porcelain=v1", "-z", "-uall")
        if status:
            shown = ", ".join(entry[3:] for entry in status.split("\0")[:5] if entry)
            raise SessionError(
                f"the work tree is not clean ({shown}): switching back would carry the changes "
                "along. Commit, stash or discard them first; nothing was changed"
            )
        with _hooks_off() as config:
            if _head_branch(top) == branch:
                origin = held["from"]
                if origin is None:
                    _git(top, "switch", "--detach", base, config=config)
                    switched_to = base
                else:
                    _git(top, "switch", "--no-guess", str(origin), config=config)
                    switched_to = str(origin)
            if exists:
                # update-ref with the old value: deletes only the tip that was counted.
                _git(top, "update-ref", "-d", f"refs/heads/{branch}", tip, config=config)
                deleted = True
    _claim(lock, raw)
    return {
        "lock": str(lock),
        "run_dir": str(held["run_dir"]),
        "branch": branch,
        "base": base,
        "aborted": abort,
        "switched_to": switched_to,
        "branch_deleted": deleted,
    }


def restore(
    repo: Path, paths: Sequence[str], source: str = "HEAD", staged_only: bool = False
) -> dict[str, Any]:
    """Reset ``paths`` in the index, and unless ``staged_only`` in the work tree, to ``source``.

    The skill's own restores (a stray, a file the verifier failed, a module taken out of a batch,
    a batch snapshot) used ``git checkout <ref> -- <path>`` and ``git restore --staged``. Both run
    ``post-checkout`` (with flag 0, a file checkout) and ``post-index-change``, so a hook reached
    through a ``core.hooksPath`` that points into the tracked tree ran on every restore. Here the
    same ``git restore`` runs with hooks off, as every writing git call in ``begin`` and ``end``
    does. Paths are literal (no glob or pathspec magic); ``.`` is the whole tree.

    ``source`` must name HEAD or an ancestor of it (the run's base, in practice): a restore puts
    back what the branch already holds or started from, never a commit from elsewhere. Refuses
    (``SessionError``) a source that is empty, starts with ``-`` or names no commit, and an empty
    path list or path. A path git does not know at ``source`` or in the index is a ``GitError``
    from ``git restore`` itself. The CLI checks the run lock first (:func:`check_run`).

    Returns the :data:`RESTORE_KEYS` record, ``source`` as the full commit id.
    """
    top, _ = _locate(repo)
    if not paths or any(not path for path in paths):
        raise SessionError("restore needs at least one path, and no path may be empty")
    if not source.strip() or source.startswith("-"):
        raise SessionError(f"--source {source!r} is not a commit")
    proc = run_git(top, "rev-parse", "--verify", "--quiet", f"{source}^{{commit}}")
    if proc.returncode != 0:
        raise SessionError(f"--source {source!r} does not name a commit; nothing was changed")
    sha = proc.stdout.decode("utf-8", "surrogateescape").strip()
    proc = run_git(top, "merge-base", "--is-ancestor", sha, "HEAD")
    if proc.returncode == 1:
        raise SessionError(
            f"--source {source!r} is neither HEAD nor an ancestor of it; nothing was changed"
        )
    if proc.returncode != 0:
        why = proc.stderr.decode("utf-8", "replace").strip()
        raise GitError(f"git merge-base failed: {why}", "merge-base")
    args = ["restore", f"--source={sha}", "--staged"]
    if not staged_only:
        args.append("--worktree")
    with _hooks_off() as config:
        proc = run_git(top, *args, "--", *paths, config=config, literal_pathspecs=True)
    if proc.returncode != 0:
        why = proc.stderr.decode("utf-8", "replace").strip()
        raise GitError(f"git restore failed: {why}", "restore")
    return {"source": sha, "paths": list(paths), "staged_only": staged_only}
