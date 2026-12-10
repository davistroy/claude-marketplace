"""Shared fixtures: throwaway git repos built from a dict of files."""

from __future__ import annotations

import hashlib
import itertools
import json
import os
import subprocess
from collections.abc import Callable, Sequence
from pathlib import Path

import pytest

GIT = [
    "git",
    "-c",
    "user.name=test",
    "-c",
    "user.email=test@example.com",
    "-c",
    "commit.gpgsign=false",
    "-c",
    "core.excludesFile=",
]
# Ignore the developer's global/system git config so rules like a global `archive/` ignore cannot
# drop files, and the system attributes file (see ``_no_system_git`` below).
GIT_ENV = {
    **os.environ,
    "GIT_CONFIG_GLOBAL": os.devnull,
    "GIT_CONFIG_NOSYSTEM": "1",
    "GIT_ATTR_NOSYSTEM": "1",
}


@pytest.fixture(autouse=True)
def _no_system_git(monkeypatch: pytest.MonkeyPatch) -> None:
    """Every git the tool starts in a test ignores the machine's system config and attributes.

    Git for Windows ships ``<prefix>/etc/gitconfig`` (``core.autocrlf=true``) and
    ``<prefix>/etc/gitattributes`` (``diff=astextplain`` rules for Office and PDF files). The tool
    refuses, by design, when a system attributes file holds any rule, and autocrlf changes what a
    blob hashes to, so without this every test would measure the runner image instead of the
    code. Tests of the system-file handling override these with their own ``monkeypatch``.
    """
    monkeypatch.setenv("GIT_CONFIG_NOSYSTEM", "1")
    monkeypatch.setenv("GIT_ATTR_NOSYSTEM", "1")


def run_git(repo: Path, *args: str) -> str:
    return subprocess.run(
        [*GIT, "-C", str(repo), *args],
        check=True,
        capture_output=True,
        text=True,
        encoding="utf-8",
        env=GIT_ENV,
    ).stdout


def _write(repo: Path, files: dict[str, str | bytes]) -> None:
    for rel, content in files.items():
        path = repo / rel
        path.parent.mkdir(parents=True, exist_ok=True)
        if isinstance(content, bytes):
            path.write_bytes(content)
        else:
            path.write_text(content, encoding="utf-8", newline="")


def write_hook(path: Path, body: str) -> Path:
    """Write an executable shell hook with LF line endings on every operating system.

    ``Path.write_text`` turns each ``\\n`` into CRLF on Windows, so ``#!/bin/sh`` would gain a CR
    and the ``sh`` that Git for Windows runs hooks with would read ``exit 1\\r`` (status 1 for the
    wrong reason) or a command named ``echo\\r``. Bytes are written, never text, and checked.
    """
    data = body.encode("utf-8")
    assert b"\r" not in data, "a hook body must use LF line endings"
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(data)
    path.chmod(path.stat().st_mode | 0o111)
    return path


@pytest.fixture
def make_repo(tmp_path: Path) -> Callable[[dict[str, str | bytes]], Path]:
    counter = itertools.count(1)

    def _make(files: dict[str, str | bytes]) -> Path:
        n = next(counter)
        repo = tmp_path / ("repo" if n == 1 else f"repo{n}")
        repo.mkdir()
        run_git(repo, "init", "-q", "-b", "main")
        _write(repo, files)
        run_git(repo, "add", "-A")
        run_git(repo, "commit", "-q", "-m", "init")
        return repo

    return _make


@pytest.fixture
def git() -> Callable[..., str]:
    return run_git


#: The branch :func:`begin_run` creates. Every writer refuses when HEAD is on any other (D79).
RUN_BRANCH = "docs/document-repo-test"
#: The subcommands that take ``--run-dir`` and refuse without the run lock.
WRITERS = frozenset({"build", "upsert-section", "commit", "backstop", "keep-local", "restore"})


def run_dir_of(repo: Path) -> Path:
    """The run directory :func:`begin_run` uses for ``repo``: beside it, never inside it."""
    return repo.parent / f"{repo.name}.run"


def begin_run(repo: Path) -> Path:
    """Take ``repo``'s run lock as the skill does before any write: ``begin`` with a run directory
    beside the repository and :data:`RUN_BRANCH`. Returns the run directory.

    ``repo`` must have a clean tree (``begin`` refuses otherwise), so call it before writing the
    files a test changes. Asserts what it set up, so a ``begin`` that did less fails here and not
    as a confusing refusal in the test (Entry 085).
    """
    from document_repo.session import LOCK_FILE, begin

    run_dir = run_dir_of(repo)
    run_dir.mkdir(exist_ok=True)
    base = run_git(repo, "rev-parse", "HEAD").strip()
    begin(repo, run_dir, RUN_BRANCH)
    common = repo / run_git(repo, "rev-parse", "--git-common-dir").strip()
    assert (common / LOCK_FILE).is_file(), "begin left no lock"
    assert run_git(repo, "symbolic-ref", "--short", "HEAD").strip() == RUN_BRANCH
    assert (run_dir / "base.txt").read_text(encoding="utf-8").strip() == base
    return run_dir


def with_run_dir(argv: Sequence[str]) -> list[str]:
    """``argv`` with ``--run-dir`` added for a writer that names ``--repo`` and no run directory.

    The run directory is :func:`run_dir_of` the ``--repo`` value, so a test written before the
    lock existed runs as the run :func:`begin_run` started. Any other argv comes back unchanged.
    """
    args = list(argv)
    if args and args[0] in WRITERS and "--run-dir" not in args and "--repo" in args:
        repo = Path(args[args.index("--repo") + 1])
        args[1:1] = ["--run-dir", str(run_dir_of(repo))]
    return args


def locked(
    make: Callable[[dict[str, str | bytes]], Path],
) -> Callable[[dict[str, str | bytes]], Path]:
    """A ``make_repo`` that also runs :func:`begin_run`: each repository it makes is on
    :data:`RUN_BRANCH` and holds a lock owned by :func:`run_dir_of` it, so every writer accepts
    it. A test module whose repositories are all written to overrides ``make_repo`` with it."""

    def _make(files: dict[str, str | bytes]) -> Path:
        repo = make(files)
        begin_run(repo)
        return repo

    return _make


@pytest.fixture
def make_locked_repo(
    make_repo: Callable[[dict[str, str | bytes]], Path],
) -> Callable[[dict[str, str | bytes]], Path]:
    """``make_repo``, then :func:`begin_run` (see :func:`locked`)."""
    return locked(make_repo)


@pytest.fixture
def commit_files(git: Callable[..., str]) -> Callable[[Path, dict[str, str | bytes], str], str]:
    def _commit(repo: Path, files: dict[str, str | bytes], message: str = "change") -> str:
        _write(repo, files)
        git(repo, "add", "-A")
        git(repo, "commit", "-q", "-m", message)
        return git(repo, "rev-parse", "HEAD").strip()

    return _commit


def explorer_marker(model: bytes = b"{}\n") -> dict[str, str | bytes]:
    """The data files a build leaves: a model.json and a state.json whose model_hash matches it."""
    state = {
        "source_commit": "0" * 40,
        "schema_version": 1,
        "model_hash": hashlib.sha256(model).hexdigest(),
        "generated_at": "2026-01-01T00:00:00Z",
    }
    return {
        "explorer/data/model.json": model,
        "explorer/data/state.json": json.dumps(state, indent=2) + "\n",
    }


@pytest.fixture
def marker() -> dict[str, str | bytes]:
    """Files that make ``explorer/`` one a build made (see ``build.is_our_explorer``)."""
    return explorer_marker()


@pytest.fixture
def hang_git(monkeypatch: pytest.MonkeyPatch) -> Callable[..., list[list[str]]]:
    """Make git outlive its timeout, deterministically: no race with a fast command.

    Call it with the git subcommands that must hang (default: all). ``READ_TIMEOUT`` becomes 1
    second, and the runner starts a Python that sleeps instead of git for those subcommands; the
    others run the real git. Returns the list of argv the runner was asked to start.
    """
    import sys

    from document_repo import gitrun

    seen: list[list[str]] = []

    def hang(*subcommands: str) -> list[list[str]]:
        real = gitrun._popen

        def popen(argv: list[str], **kwargs: object) -> object:
            seen.append(argv)
            if not subcommands or any(a in subcommands for a in argv):
                argv = [sys.executable, "-c", "import time; time.sleep(30)"]
            return real(argv, **kwargs)

        monkeypatch.setattr(gitrun, "READ_TIMEOUT", 1)
        monkeypatch.setattr(gitrun, "_popen", popen)
        return seen

    return hang


def build_synthetic_repo(
    root: Path, n: int, *, commit_edit: bool = True, extra: dict[str, str] | None = None
) -> tuple[Path, str]:
    """A repository of ``n`` Python files at depths 0-4 and the base commit to judge them against.

    A tracked root ``.gitattributes`` and two nested ones (harmless rules) make the attribute
    check read real files. The base commit holds the files; every file then gets one added
    comment line, committed when ``commit_edit`` (the ``backstop`` shape) or left in the work
    tree (the ``verify`` and ``commit`` shape). ``extra`` adds work-tree files after the edit.
    Returns ``(repo, base_sha)``.
    """
    repo = root / "synthetic"
    repo.mkdir()
    run_git(repo, "init", "-q", "-b", "main")
    rels = []
    for i in range(n):
        depth = i % 5
        rels.append("/".join([*(f"d{k}" for k in range(depth)), f"mod{i}.py"]))
    base_files: dict[str, str | bytes] = {
        ".gitattributes": "*.md text\n",
        "d0/d1/.gitattributes": "*.txt text\n",
        "d0/d1/d2/d3/.gitattributes": "*.rst text\n",
    }
    base_files.update({rel: f"def f{i}():\n    return {i}\n" for i, rel in enumerate(rels)})
    _write(repo, base_files)
    run_git(repo, "add", "-A")
    run_git(repo, "commit", "-q", "-m", "base")
    base = run_git(repo, "rev-parse", "HEAD").strip()
    _write(repo, {rel: f"# note {i}\ndef f{i}():\n    return {i}\n" for i, rel in enumerate(rels)})
    if commit_edit:
        run_git(repo, "add", "-A")
        run_git(repo, "commit", "-q", "-m", "comments")
    _write(repo, dict(extra or {}))
    return repo, base
