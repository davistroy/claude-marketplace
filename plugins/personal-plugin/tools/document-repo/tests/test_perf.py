"""Performance guards for the verifier: a git-process budget in the default suite, and a
wall-clock backstop timing behind the ``perf`` marker.

A process count is the same on every machine; a duration is not. So the regression guard counts
git processes (``test_git_process_budget``) and the timing (``test_backstop_timing``) stays a
manual run: ``pytest -m perf -s``.

Baseline, measured 2026-12-09 on main at ``a87949b`` (Phase 5), git 2.x, N = 50 judged files
(depths 0-4, a root and two nested ``.gitattributes``; the precheck case adds one more file
that is not comment-only, so the precheck refuses and nothing is committed). Counts are every
process ``gitrun._popen`` starts; per-file is the total over the files judged:

=====================  ======  ========  =================================================
case                   total   per file  note
=====================  ======  ========  =================================================
``verify``             780     15.60     ``verify_file`` once per file, 50 files
commit precheck        916     17.96     51 files judged (50 comment-only + 1 refused)
``backstop``           954     19.08     50 files; includes the one-off merge-base/status
=====================  ======  ========  =================================================

After Phase 6 (items 6.2-6.4: batched attribute-source check, batched backstop reads, one diff
per file) the same repository measures verify 600, commit precheck 321, backstop 28 (0.7 s for
1,000 files). The budget below is those counts plus a margin of 3 processes. A change that adds a
git process per file adds 50 or 51, far past the margin, and fails the test; one that removes some
should lower the budget in the same commit.
"""

from __future__ import annotations

import json
import subprocess
import sys
import time
from collections import Counter
from collections.abc import Callable, Iterator
from contextlib import contextmanager
from pathlib import Path

import pytest

from conftest import build_synthetic_repo
from document_repo import gitrun
from document_repo.commit import backstop, commit_paths
from document_repo.gitrun import subcommand
from document_repo.verify import verify_file

N = 50
RUN_PY = Path(__file__).resolve().parents[1] / "run.py"

#: Git processes allowed over N judged files, per case: the measured count (600, 321, 28) plus a
#: margin of 3. The counts are deterministic for a given git, so the margin only absorbs a one-off
#: call (a config or rev-parse) differing between git versions; it must stay far below N, because
#: a per-file regression adds N processes and has to fail. See the module docstring.
BUDGET = {"verify": 603, "commit precheck": 324, "backstop": 31}


@contextmanager
def counting(monkeypatch: pytest.MonkeyPatch) -> Iterator[Counter[str]]:
    """Count every git process ``gitrun`` starts, by subcommand. ``_popen`` is the one hook."""
    seen: Counter[str] = Counter()
    real = gitrun._popen

    def popen(argv: list[str], **kwargs: object) -> object:
        seen[subcommand(argv[argv.index("-C") + 2 :])] += 1
        return real(argv, **kwargs)

    with monkeypatch.context() as m:
        m.setattr(gitrun, "_popen", popen)
        yield seen


def _verify(repo: Path, base: str) -> int:
    files = sorted(p.relative_to(repo).as_posix() for p in repo.rglob("mod*.py"))
    assert len(files) == N
    for rel in files:
        assert verify_file(repo, rel, base).ok
    return N


def _precheck(repo: Path, base: str) -> int:
    # One file that is not comment-only makes the precheck refuse after it judged every file, so
    # no commit is made and the count is the precheck alone.
    paths = sorted(p.relative_to(repo).as_posix() for p in repo.rglob("*.py"))
    outcome = commit_paths(repo, paths, ["msg"], base)
    assert outcome.status == "precheck"
    assert len(outcome.verify) == 1  # only the bad file; the N comment-only files passed
    return N + 1


def _backstop(repo: Path, base: str) -> int:
    result = backstop(repo, base)
    assert result["ok"], result
    return N


CASES: dict[str, tuple[Callable[[Path, str], int], bool, dict[str, str]]] = {
    "verify": (_verify, False, {}),
    "commit precheck": (_precheck, False, {"bad.py": "def g():\n    return 2\n"}),
    "backstop": (_backstop, True, {}),
}


@pytest.mark.parametrize("case", list(CASES))
def test_git_process_budget(
    case: str, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    run, committed, extra = CASES[case]
    repo, base = build_synthetic_repo(tmp_path, N, commit_edit=committed, extra=extra)
    with counting(monkeypatch) as seen:
        judged = run(repo, base)
    total = sum(seen.values())
    with capsys.disabled():
        print(
            f"\n[git-process budget] {case}: {total} processes over {judged} files = "
            f"{total / judged:.2f} per file; {dict(sorted(seen.items()))}"
        )
    assert total <= BUDGET[case], f"{case}: {total} git processes, budget {BUDGET[case]}: {seen}"


@pytest.mark.perf
def test_backstop_timing(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    """Time ``backstop`` over 1,000 files through the launcher; the 10-minute Bash timeout is the
    ceiling, 60 seconds the Phase 6 target. Run manually: ``pytest -m perf -s``."""
    repo, base = build_synthetic_repo(tmp_path, 1000)
    argv = [
        sys.executable,
        "-I",
        "-S",
        str(RUN_PY),
        "backstop",
        "--repo",
        str(repo),
        "--base",
        base,
    ]
    start = time.perf_counter()
    proc = subprocess.run(argv, capture_output=True, text=True, encoding="utf-8", timeout=600)
    seconds = time.perf_counter() - start
    with capsys.disabled():
        print(f"\n[backstop timing] 1000 files: {seconds:.1f} s; command: {' '.join(argv)}")
    assert proc.returncode == 0, proc.stderr
    assert json.loads(proc.stdout)["ok"]
