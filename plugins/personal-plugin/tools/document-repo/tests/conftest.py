"""Shared fixtures: throwaway git repos built from a dict of files."""

from __future__ import annotations

import hashlib
import itertools
import json
import os
import subprocess
from collections.abc import Callable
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
# drop files.
GIT_ENV = {**os.environ, "GIT_CONFIG_GLOBAL": os.devnull, "GIT_CONFIG_NOSYSTEM": "1"}


def run_git(repo: Path, *args: str) -> str:
    return subprocess.run(
        [*GIT, "-C", str(repo), *args], check=True, capture_output=True, text=True, env=GIT_ENV
    ).stdout


def _write(repo: Path, files: dict[str, str | bytes]) -> None:
    for rel, content in files.items():
        path = repo / rel
        path.parent.mkdir(parents=True, exist_ok=True)
        if isinstance(content, bytes):
            path.write_bytes(content)
        else:
            path.write_text(content, encoding="utf-8")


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
