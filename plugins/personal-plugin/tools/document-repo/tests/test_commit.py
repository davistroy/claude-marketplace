"""``document_repo commit`` and ``backstop``: every failure path, in real throwaway repos.

The cases named S*, F* and B* are the probes from the task-13 re-review that the old hand-filled
shell block failed or mishandled. Each one now has a test here.
"""

from __future__ import annotations

import json
import os
import re
import shlex
import shutil
import subprocess
import sys
from collections.abc import Callable
from pathlib import Path
from typing import Any

import pytest

import document_repo.commit as commit_mod
from conftest import RUN_BRANCH, locked, run_dir_of, with_run_dir, write_hook
from document_repo import changes as changes_mod
from document_repo import gitrun
from document_repo import manifest as manifest_mod
from document_repo.cli import main

M = "x = 1\n"
M_COMMENTED = "# Why: x is the answer.\nx = 1\n"
M_CHANGED = "x = 2\n"
N = "y = 1\n"
N_COMMENTED = "# Why: y.\ny = 1\n"


@pytest.fixture(autouse=True)
def _git_identity(monkeypatch: pytest.MonkeyPatch) -> None:
    """The tool runs plain ``git``: give it an identity and no global or system config."""
    monkeypatch.setenv("GIT_CONFIG_GLOBAL", os.devnull)
    monkeypatch.setenv("GIT_CONFIG_NOSYSTEM", "1")
    for role in ("AUTHOR", "COMMITTER"):
        monkeypatch.setenv(f"GIT_{role}_NAME", "test")
        monkeypatch.setenv(f"GIT_{role}_EMAIL", "test@example.com")


@pytest.fixture
def make_repo(
    make_repo: Callable[[dict[str, str | bytes]], Path],
) -> Callable[[dict[str, str | bytes]], Path]:
    """Every repository in this module is one a run has begun on (``begin_run``): it holds the
    run lock and HEAD is on ``RUN_BRANCH``, so ``commit`` and ``backstop`` accept it (D79)."""
    return locked(make_repo)


def run(capsys: pytest.CaptureFixture[str], *argv: str) -> tuple[int, dict[str, Any]]:
    # A writer gets the --run-dir of the run begin_run started on its --repo.
    code = main(with_run_dir(argv))
    cap = capsys.readouterr()
    result = json.loads(cap.out) if cap.out.strip() else {}
    result["_err"] = cap.err
    return code, result


def commit(
    capsys: pytest.CaptureFixture[str],
    repo: Path,
    *files: str,
    ref: str | None = "HEAD",
    msg: str = "docs(m): add comments",
    extra: tuple[str, ...] = (),
) -> tuple[int, dict[str, Any]]:
    mode = ["--verify-against", ref] if ref is not None else ["--no-content-check"]
    return run(capsys, "commit", "--repo", str(repo), *mode, "-m", msg, *extra, "--", *files)


def head(git: Callable[..., str], repo: Path) -> str:
    return git(repo, "rev-parse", "HEAD").strip()


def hook(repo: Path, name: str, body: str) -> None:
    write_hook(repo / ".git" / "hooks" / name, "#!/bin/sh\n" + body)


def staged(git: Callable[..., str], repo: Path) -> str:
    return git(repo, "diff", "--cached", "--name-only")


# --- success -------------------------------------------------------------------------------------


def test_comment_commit_ok(make_repo, git, capsys) -> None:
    repo = make_repo({"a/m.py": M, "a/n.py": N})
    pre = head(git, repo)
    (repo / "a/m.py").write_text(M_COMMENTED, encoding="utf-8", newline="")
    code, out = commit(capsys, repo, "a/m.py", "a/n.py", msg="subject", extra=("-m", "body"))
    assert code == 0 and out["status"] == "ok", out
    assert out["paths"] == ["a/m.py"] and out["sha"] == head(git, repo)
    assert git(repo, "rev-parse", "HEAD~1").strip() == pre
    assert git(repo, "log", "-1", "--format=%B").strip() == "subject\n\nbody"
    assert git(repo, "status", "--porcelain") == ""


def test_path_with_spaces_s1b(make_repo, git, capsys) -> None:
    repo = make_repo({"a/my file.py": M, "a/m.py": N})
    (repo / "a/my file.py").write_text(M_COMMENTED, encoding="utf-8", newline="")
    (repo / "a/m.py").write_text(N_COMMENTED, encoding="utf-8", newline="")
    code, out = commit(capsys, repo, "a/my file.py", "a/m.py")
    assert code == 0, out
    assert out["paths"] == ["a/m.py", "a/my file.py"]


def test_glob_characters_are_literal(make_repo, capsys) -> None:
    repo = make_repo({"a/[x].py": M, "a/x.py": N})
    (repo / "a/[x].py").write_text(M_COMMENTED, encoding="utf-8", newline="")
    (repo / "a/x.py").write_text(N_COMMENTED, encoding="utf-8", newline="")
    code, out = commit(capsys, repo, "a/[x].py")
    assert code == 0 and out["paths"] == ["a/[x].py"], out


def test_absolute_path_inside_repo(make_repo, capsys) -> None:
    repo = make_repo({"m.py": M})
    (repo / "m.py").write_text(M_COMMENTED, encoding="utf-8", newline="")
    code, out = commit(capsys, repo, str(repo / "m.py"))
    assert code == 0 and out["paths"] == ["m.py"], out


def test_deletion_without_content_check(make_repo, git, capsys) -> None:
    repo = make_repo({"docs/old.md": "x\n", "keep.md": "k\n"})
    (repo / "docs/old.md").unlink()
    code, out = commit(capsys, repo, "docs/old.md", ref=None)
    assert code == 0 and out["paths"] == ["docs/old.md"], out
    assert git(repo, "ls-files", "docs") == ""


def test_deletion_with_content_check_is_a_precheck_failure(make_repo, git, capsys) -> None:
    repo = make_repo({"m.py": M})
    pre = head(git, repo)
    (repo / "m.py").unlink()
    code, out = commit(capsys, repo, "m.py")
    assert code == 1 and out["status"] == "precheck", out
    assert head(git, repo) == pre and staged(git, repo) == ""


def _put(root: Path, files: dict) -> None:
    for rel, content in files.items():
        path = root / rel
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(content if isinstance(content, bytes) else content.encode("utf-8"))


def test_directory_with_new_files(make_repo, marker, capsys) -> None:
    repo = make_repo({"src.py": M})
    (repo / "explorer/data").mkdir(parents=True)
    (repo / "explorer/index.html").write_text("<p>hi</p>\n", encoding="utf-8", newline="")
    _put(repo, marker)
    code, out = commit(capsys, repo, "explorer", ref=None)
    assert code == 0, out
    assert out["paths"] == [
        "explorer/data/model.json",
        "explorer/data/state.json",
        "explorer/index.html",
    ]


def test_no_content_check_refuses_a_template_name_without_a_build_marker(
    make_repo, git, capsys
) -> None:
    # A target's own explorer/app.js, with no state.json from a build, is not the skill's.
    repo = make_repo({"explorer/app.js": "var mine = 1;\n"})
    pre = head(git, repo)
    (repo / "explorer/app.js").write_text("var mine = 2;\n", encoding="utf-8", newline="")
    code, out = commit(capsys, repo, "explorer", ref=None)
    assert code == 2 and "explorer/app.js" in out["_err"], out
    assert head(git, repo) == pre and staged(git, repo) == ""


def test_no_content_check_refuses_a_template_name_behind_a_foreign_state(
    make_repo, git, capsys
) -> None:
    # r2/p1: the target's own state.json is not the build's marker.
    repo = make_repo(
        {
            "explorer/app.js": "export function realCode() { return 42; }\n",
            "explorer/data/state.json": '{"saved": "ui state"}\n',
        }
    )
    pre = head(git, repo)
    (repo / "explorer/app.js").write_text(
        "export function realCode() { return 0; }\n", encoding="utf-8", newline=""
    )
    code, out = commit(capsys, repo, "explorer", ref=None)
    assert code == 2 and "explorer/app.js" in out["_err"], out
    assert head(git, repo) == pre and staged(git, repo) == ""


@pytest.mark.parametrize("trusted", [False, True])
def test_no_content_check_refuses_target_code_under_explorer_data(
    make_repo, git, capsys, marker, trusted: bool
) -> None:
    # r2/p3 (no marker) and r2/p4 (a stray next to a build's data).
    repo = make_repo({"explorer/data/loader.js": "export const f = () => 1;\n"})
    if trusted:
        _put(repo, marker)
        git(repo, "add", "-A")
        git(repo, "commit", "-q", "-m", "build")
    pre = head(git, repo)
    (repo / "explorer/data/loader.js").write_text(
        "export const f = () => 2;\n", encoding="utf-8", newline=""
    )
    (repo / "explorer/data/x.js").write_text("x\n", encoding="utf-8", newline="")
    code, out = commit(capsys, repo, "explorer", ref=None)
    assert code == 2 and "explorer/data/loader.js" in out["_err"], out
    assert "explorer/data/x.js" in out["_err"]
    assert head(git, repo) == pre and staged(git, repo) == ""


def test_no_content_check_refuses_a_target_file_under_explorer(make_repo, git, capsys) -> None:
    repo = make_repo({"explorer/app.py": "x = 1\n"})
    pre = head(git, repo)
    (repo / "explorer/app.py").write_text("x = 2\n", encoding="utf-8", newline="")
    (repo / "explorer/index.html").write_text("<p>hi</p>\n", encoding="utf-8", newline="")
    code, out = commit(capsys, repo, "explorer", ref=None)
    assert code == 2 and "explorer/app.py" in out["_err"], out
    assert head(git, repo) == pre and staged(git, repo) == ""


def test_foreign_index_entry_is_left_out(make_repo, git, capsys) -> None:
    repo = make_repo({"m.py": M, "other.py": N})
    (repo / "m.py").write_text(M_COMMENTED, encoding="utf-8", newline="")
    (repo / "other.py").write_text(M_CHANGED, encoding="utf-8", newline="")
    git(repo, "add", "other.py")
    code, out = commit(capsys, repo, "m.py")
    assert code == 0 and out["paths"] == ["m.py"], out
    assert (repo / "other.py").read_text(encoding="utf-8") == M_CHANGED
    assert staged(git, repo) == ""


def test_message_is_never_shell_evaluated_f4(make_repo, git, capsys, tmp_path) -> None:
    repo = make_repo({"m.py": M})
    (repo / "m.py").write_text(M_COMMENTED, encoding="utf-8", newline="")
    msg = f"broke `touch {tmp_path}/PWNED` $(touch {tmp_path}/PWNED2) $HOME"
    code, _ = commit(capsys, repo, "m.py", msg=msg)
    assert code == 0
    assert git(repo, "log", "-1", "--format=%s").strip() == msg
    assert not (tmp_path / "PWNED").exists() and not (tmp_path / "PWNED2").exists()


def test_skip_when_nothing_differs(make_repo, git, capsys) -> None:
    repo = make_repo({"m.py": M})
    pre = head(git, repo)
    code, out = commit(capsys, repo, "m.py")
    assert code == 0 and out["status"] == "skip"
    assert head(git, repo) == pre


def test_restore_commit_against_base(make_repo, git, commit_files, capsys) -> None:
    repo = make_repo({"m.py": M})
    base = head(git, repo)
    commit_files(repo, {"m.py": M_COMMENTED}, "comments")
    git(repo, "checkout", base, "--", "m.py")
    git(repo, "reset", "-q")
    code, out = commit(capsys, repo, "m.py", ref=base, msg="revert(m): remove comments")
    assert code == 0, out
    assert git(repo, "diff", base, "HEAD") == ""


needs_symlinks = pytest.mark.skipif(
    sys.platform == "win32", reason="creating a symlink needs a privilege on Windows"
)


@needs_symlinks
def test_untracked_symlink_stray_is_hashed(make_repo, capsys) -> None:
    repo = make_repo({"m.py": M})
    (repo / "m.py").write_text(M_COMMENTED, encoding="utf-8", newline="")
    (repo / "link").symlink_to("m.py")
    code, out = commit(capsys, repo, "m.py")
    assert code == 0 and out["strays"] == [], out


# --- bad input: exit 2, nothing touched -----------------------------------------------------------


@pytest.mark.parametrize(
    ("files", "why"),
    [
        ((), "no paths"),
        (("nope.py",), "does not exist"),
        (("<path>",), "does not exist"),
        (("",), "empty path"),
        (("../x.py",), "outside"),
        (("/etc/hosts",), "outside"),
        ((".",), "whole repository"),
        ((".git/config",), "inside .git"),
    ],
)
def test_bad_paths_exit_2(make_repo, git, capsys, files, why) -> None:
    repo = make_repo({"m.py": M})
    (repo / "m.py").write_text(M_COMMENTED, encoding="utf-8", newline="")
    git(repo, "add", "m.py")
    code = main(
        with_run_dir(
            ["commit", "--repo", str(repo), "--verify-against", "HEAD", "-m", "s", "--", *files]
        )
    )
    err = capsys.readouterr().err
    assert code == 2 and why in err, err
    assert staged(git, repo) == "m.py\n", "bad input must not touch the index"


def test_a_path_on_another_drive_is_outside_exit_2(make_repo, git, capsys, monkeypatch) -> None:
    # On Windows os.path.relpath raises ValueError for a path on another drive ("path is on
    # mount 'D:', start on mount 'C:'"). That is bad input, refused as outside, not a crash.
    repo = make_repo({"m.py": M})
    (repo / "m.py").write_text(M_COMMENTED, encoding="utf-8", newline="")
    git(repo, "add", "m.py")
    real = os.path.relpath

    def relpath(path: str, start: str | None = None) -> str:
        if os.path.basename(path) == "elsewhere.py":
            raise ValueError("path is on mount 'D:', start on mount 'C:'")
        return real(path, start)

    monkeypatch.setattr(commit_mod.os.path, "relpath", relpath)
    code = main(
        with_run_dir(
            ["commit", "--repo", str(repo), "--verify-against", "HEAD", "-m", "s", "--"]
            + ["elsewhere.py"]
        )
    )
    err = capsys.readouterr().err
    assert code == 2 and "'elsewhere.py' is outside the repository" in err, err
    assert staged(git, repo) == "m.py\n", "bad input must not touch the index"


def test_ignored_file_exit_2(make_repo, capsys) -> None:
    repo = make_repo({".gitignore": "*.log\n", "m.py": M})
    (repo / "x.log").write_text("log\n", encoding="utf-8", newline="")
    code, out = commit(capsys, repo, "x.log", ref=None)
    assert code == 2 and "ignored" in out["_err"]


@needs_symlinks
def test_symlinked_parent_outside_repo_exit_2(make_repo, tmp_path, capsys) -> None:
    repo = make_repo({"m.py": M})
    outside = tmp_path / "outside"
    outside.mkdir()
    (outside / "f.py").write_text(M, encoding="utf-8", newline="")
    (repo / "out").symlink_to(outside)
    code, out = commit(capsys, repo, "out/f.py", ref=None)
    assert code == 2 and "resolves outside" in out["_err"]


def test_subdirectory_repo_exit_2(make_repo, capsys) -> None:
    repo = make_repo({"a/m.py": M})
    code, out = commit(capsys, repo / "a", "m.py")
    assert code == 2 and "top level" in out["_err"]


def test_not_a_repo_exit_2(tmp_path, capsys) -> None:
    code, out = commit(capsys, tmp_path, "m.py")
    # The run check comes first, and a directory outside git holds no run lock.
    assert code == 2 and "top level of a git work tree" in out["_err"], out
    with pytest.raises(commit_mod.InputError, match="not inside a git work tree"):
        commit_mod.commit_paths(tmp_path, ["m.py"], ["s"], "HEAD")


def test_wrong_repo_f1(make_repo, git, capsys, monkeypatch) -> None:
    """The old block's ``cd ""`` stayed in the cwd and committed there. Now --repo is explicit."""
    target = make_repo({"m.py": M})
    other = make_repo({"m.py": M})
    (target / "m.py").write_text(M_COMMENTED, encoding="utf-8", newline="")
    (other / "m.py").write_text(M_COMMENTED, encoding="utf-8", newline="")
    other_head = head(git, other)
    monkeypatch.chdir(other)
    code, _ = commit(capsys, target, "m.py")
    assert code == 0
    assert (
        head(git, other) == other_head
        and (other / "m.py").read_text(encoding="utf-8") == M_COMMENTED
    )
    with pytest.raises(SystemExit) as exc:
        main(["commit", "--repo", "", "--verify-against", "HEAD", "-m", "s", "--", "m.py"])
    assert exc.value.code == 2, "an empty --repo is refused, not read as the cwd"
    assert head(git, other) == other_head


def test_backstop_empty_repo_refused(capsys) -> None:
    with pytest.raises(SystemExit) as exc:
        main(["backstop", "--repo", " ", "--base", "HEAD"])
    assert exc.value.code == 2


@pytest.mark.parametrize("ref", ["", "  ", "no-such-ref", "/base.txt"])
def test_bad_verify_ref_exit_2_f2_f3(make_repo, git, capsys, ref) -> None:
    repo = make_repo({"m.py": M})
    pre = head(git, repo)
    (repo / "m.py").write_text(M_CHANGED, encoding="utf-8", newline="")
    code, _ = commit(capsys, repo, "m.py", ref=ref)
    assert code == 2
    assert head(git, repo) == pre


def test_mode_is_required(make_repo, capsys) -> None:
    repo = make_repo({"m.py": M})
    with pytest.raises(SystemExit) as exc:
        main(["commit", "--repo", str(repo), "-m", "s", "--", "m.py"])
    assert exc.value.code == 2


def test_modes_are_exclusive(make_repo, capsys) -> None:
    repo = make_repo({"m.py": M})
    with pytest.raises(SystemExit) as exc:
        main(
            ["commit", "--repo", str(repo), "--verify-against", "HEAD", "--no-content-check"]
            + ["-m", "s", "--", "m.py"]
        )
    assert exc.value.code == 2


def test_empty_message_exit_2(make_repo, capsys) -> None:
    repo = make_repo({"m.py": M})
    (repo / "m.py").write_text(M_COMMENTED, encoding="utf-8", newline="")
    code, out = commit(capsys, repo, "m.py", msg=" ")
    assert code == 2 and "message is empty" in out["_err"]


def test_repo_without_commits_exit_2(tmp_path, git, capsys) -> None:
    git(tmp_path, "init", "-q")
    (tmp_path / "m.py").write_text(M, encoding="utf-8", newline="")
    # begin refuses a repository without a commit, so no run can hold its lock.
    code, out = commit(capsys, tmp_path, "m.py", ref=None)
    assert code == 2 and "no run lock" in out["_err"], out
    with pytest.raises(commit_mod.InputError, match="HEAD"):
        commit_mod.commit_paths(tmp_path, ["m.py"], ["s"], None)


def test_git_error_is_exit_2(make_repo, capsys, monkeypatch) -> None:
    repo = make_repo({"m.py": M})

    def boom(*args: Any, **kwargs: Any) -> Any:
        raise commit_mod.GitError("git add failed: disk full")

    monkeypatch.setattr(commit_mod, "commit_paths", boom)
    code, out = commit(capsys, repo, "m.py")
    assert code == 2 and out["status"] == "error"


# --- precheck ------------------------------------------------------------------------------------


def test_precheck_rejects_code_change(make_repo, git, capsys) -> None:
    repo = make_repo({"m.py": M, "n.py": N})
    pre = head(git, repo)
    (repo / "m.py").write_text(M_CHANGED, encoding="utf-8", newline="")
    (repo / "n.py").write_text(N_COMMENTED, encoding="utf-8", newline="")
    code, out = commit(capsys, repo, "m.py", "n.py")
    assert code == 1 and out["status"] == "precheck"
    assert [r["path"] for r in out["verify"]] == ["m.py"]
    assert head(git, repo) == pre and staged(git, repo) == ""
    assert (repo / "m.py").read_text(encoding="utf-8") == M_CHANGED, (
        "the caller decides what to restore"
    )


# --- hooks and post-commit checks ----------------------------------------------------------------


def test_hook_rewrites_and_restages_is_undone(make_repo, git, capsys) -> None:
    repo = make_repo({"m.py": M})
    pre = head(git, repo)
    hook(repo, "pre-commit", "printf 'x = 9\\n' > m.py\ngit add m.py\n")
    (repo / "m.py").write_text(M_COMMENTED, encoding="utf-8", newline="")
    code, out = commit(capsys, repo, "m.py")
    assert code == 1 and out["status"] == "undone", out
    assert "not comment-only" in out["detail"]
    assert head(git, repo) == pre and staged(git, repo) == ""
    assert (repo / "m.py").read_text(encoding="utf-8") == M, "restored to the old HEAD"
    assert out["restored"] == ["m.py"]


def test_hook_rewrites_without_staging_is_undone(make_repo, git, capsys) -> None:
    repo = make_repo({"m.py": M})
    pre = head(git, repo)
    hook(repo, "pre-commit", "printf '# hook\\nx = 1\\n' > m.py\n")
    (repo / "m.py").write_text(M_COMMENTED, encoding="utf-8", newline="")
    code, out = commit(capsys, repo, "m.py")
    assert code == 1 and out["status"] == "undone"
    assert "work tree differs" in out["detail"]
    assert head(git, repo) == pre and (repo / "m.py").read_text(encoding="utf-8") == M


def test_hook_adds_a_file_is_undone(make_repo, git, capsys) -> None:
    repo = make_repo({"m.py": M})
    pre = head(git, repo)
    hook(repo, "pre-commit", "echo extra > extra.txt\ngit add extra.txt\n")
    (repo / "m.py").write_text(M_COMMENTED, encoding="utf-8", newline="")
    code, out = commit(capsys, repo, "m.py")
    assert code == 1 and out["status"] == "undone"
    assert "extra.txt" in out["detail"]
    assert head(git, repo) == pre and staged(git, repo) == ""
    assert "extra.txt" in out["strays"]


def test_hook_adds_a_file_docs_commit_keeps_the_work(make_repo, git, capsys) -> None:
    repo = make_repo({"README.md": "old\n"})
    pre = head(git, repo)
    hook(repo, "pre-commit", "echo extra > extra.txt\ngit add extra.txt\n")
    (repo / "README.md").write_text("new docs\n", encoding="utf-8", newline="")
    code, out = commit(capsys, repo, "README.md", ref=None)
    assert code == 1 and out["status"] == "undone"
    assert head(git, repo) == pre
    assert (repo / "README.md").read_text(encoding="utf-8") == "new docs\n", "docs work kept"


def test_hook_rewrites_docs_without_staging_restores_staged_bytes(
    make_repo, git, capsys, marker
) -> None:
    repo = make_repo({"README.md": "old\n"})
    hook(repo, "pre-commit", "printf 'hooked\\n' > README.md\necho junk > explorer/data/x.txt\n")
    _put(repo, marker)
    (repo / "explorer/index.html").write_text("a\n", encoding="utf-8", newline="")
    (repo / "README.md").write_text("new docs\n", encoding="utf-8", newline="")
    code, out = commit(capsys, repo, "README.md", "explorer", ref=None)
    assert code == 1 and out["status"] == "undone", out
    assert (repo / "README.md").read_text(encoding="utf-8") == "new docs\n"
    hook_file = repo / "explorer/data/x.txt"
    assert not hook_file.exists(), "a file the hook made under the list is removed"
    assert (repo / "explorer/index.html").read_text(encoding="utf-8") == "a\n"


def test_hook_edits_another_modules_file_s4(make_repo, git, capsys) -> None:
    repo = make_repo({"a/m.py": M, "b/n.py": N})
    hook(repo, "pre-commit", "printf 'y = 5\\n' > b/n.py\n")
    (repo / "a/m.py").write_text(M_COMMENTED, encoding="utf-8", newline="")
    (repo / "b/n.py").write_text(N_COMMENTED, encoding="utf-8", newline="")
    code, out = commit(capsys, repo, "a/m.py")
    assert code == 0 and out["status"] == "ok"
    assert out["strays"] == ["b/n.py"], "the damage to another module is reported"
    code, out = commit(capsys, repo, "b/n.py", extra=("--skip-hooks",))
    assert code == 1 and out["status"] == "precheck", "and that module's own commit refuses it"


def test_hook_exits_nonzero(make_repo, git, capsys) -> None:
    repo = make_repo({"m.py": M})
    pre = head(git, repo)
    hook(repo, "pre-commit", "echo 'lint failed' >&2\nexit 1\n")
    (repo / "m.py").write_text(M_COMMENTED, encoding="utf-8", newline="")
    code, out = commit(capsys, repo, "m.py")
    assert code == 1 and out["status"] == "commit-failed"
    assert "pre-commit" in out["detail"] and "lint failed" in out["git_output"]
    assert head(git, repo) == pre and staged(git, repo) == ""
    assert (repo / "m.py").read_text(encoding="utf-8") == M_COMMENTED and out["restored"] == []


def test_hook_fixes_then_fails_s3_minor2(make_repo, git, capsys) -> None:
    repo = make_repo({"m.py": 'S = "a"\n'})
    hook(repo, "pre-commit", "printf 'S = \"b\"\\n' > m.py\nexit 1\n")
    (repo / "m.py").write_text('# Why.\nS = "a"\n', encoding="utf-8", newline="")
    code, out = commit(capsys, repo, "m.py")
    assert code == 1 and out["status"] == "commit-failed"
    assert out["restored"] == ["m.py"]
    assert (repo / "m.py").read_text(encoding="utf-8") == '# Why.\nS = "a"\n', (
        "the verified bytes are back"
    )


def test_skip_hooks_bypasses_hook(make_repo, capsys) -> None:
    repo = make_repo({"m.py": M})
    hook(repo, "pre-commit", "exit 1\n")
    (repo / "m.py").write_text(M_COMMENTED, encoding="utf-8", newline="")
    code, out = commit(capsys, repo, "m.py", extra=("--skip-hooks",))
    assert code == 0 and out["status"] == "ok"


def test_signing_failure_is_not_called_a_hook_minor3(make_repo, git, capsys) -> None:
    repo = make_repo({"m.py": M})
    git(repo, "config", "commit.gpgsign", "true")
    git(repo, "config", "gpg.program", "false")
    hook(repo, "pre-commit", "exit 0\n")
    (repo / "m.py").write_text(M_COMMENTED, encoding="utf-8", newline="")
    code, out = commit(capsys, repo, "m.py")
    assert code == 1 and out["status"] == "commit-failed"
    assert "sign" in out["detail"] and "hooks ran" not in out["detail"], out


def test_commit_failure_without_hooks_message(make_repo) -> None:
    repo = make_repo({"m.py": M})
    assert "no commit hook ran" in commit_mod._commit_failure(repo, "fatal: x", skip_hooks=True)


def test_commit_failure_with_absolute_hooks_path(make_repo, git, tmp_path) -> None:
    repo = make_repo({"m.py": M})
    hooks = tmp_path / "hooks"
    hooks.mkdir()
    write_hook(hooks / "commit-msg", "#!/bin/sh\nexit 1\n")
    git(repo, "config", "core.hooksPath", str(hooks))
    assert "commit-msg" in commit_mod._commit_failure(repo, "x", skip_hooks=False)


def test_undo_keeps_other_modules_edits(make_repo, git, capsys) -> None:
    repo = make_repo({"a/m.py": M, "b/n.py": N, "c/new_dir_keep.py": N})
    pre = head(git, repo)
    hook(repo, "pre-commit", "printf 'x = 9\\n' > a/m.py\ngit add a/m.py\n")
    (repo / "a/m.py").write_text(M_COMMENTED, encoding="utf-8", newline="")
    (repo / "b/n.py").write_text(N_COMMENTED, encoding="utf-8", newline="")
    (repo / "c/untracked.py").write_text("z = 1\n", encoding="utf-8", newline="")
    code, out = commit(capsys, repo, "a/m.py")
    assert code == 1 and out["status"] == "undone"
    assert head(git, repo) == pre
    assert (repo / "b/n.py").read_text(encoding="utf-8") == N_COMMENTED
    assert (repo / "c/untracked.py").read_text(encoding="utf-8") == "z = 1\n"
    assert out["strays"] == []


def test_undo_of_restore_commit_for_a_deleted_file_b4_minor5(
    make_repo, git, commit_files, capsys
) -> None:
    repo = make_repo({"m.py": M, "keep.py": N})
    base = head(git, repo)
    git(repo, "rm", "-q", "m.py")
    git(repo, "commit", "-q", "-m", "delete m.py")
    pre = head(git, repo)
    git(repo, "checkout", base, "--", "m.py")
    git(repo, "reset", "-q")
    hook(repo, "pre-commit", "printf 'x = 9\\n' > m.py\ngit add m.py\n")
    code, out = commit(capsys, repo, "m.py", ref=base)
    assert code == 1 and out["status"] == "undone", out
    assert head(git, repo) == pre
    assert not (repo / "m.py").exists(), "restored to the old HEAD, which lacks the file"
    assert git(repo, "status", "--porcelain") == ""


def test_undo_restore_failure_is_stop(make_repo, git, capsys, monkeypatch) -> None:
    repo = make_repo({"m.py": M})
    hook(repo, "pre-commit", "printf 'x = 9\\n' > m.py\ngit add m.py\n")
    (repo / "m.py").write_text(M_COMMENTED, encoding="utf-8", newline="")

    def fail(*args: Any) -> list[str]:
        raise commit_mod.GitError("could not restore m.py")

    monkeypatch.setattr(commit_mod, "_restore", fail)
    code, out = commit(capsys, repo, "m.py")
    assert code == 1 and out["status"] == "stop" and "could not restore" in out["detail"]


def test_restore_reports_what_it_cannot_fix(make_repo, git, monkeypatch) -> None:
    repo = make_repo({"m.py": M})
    (repo / "m.py").write_text(M_CHANGED, encoding="utf-8", newline="")
    monkeypatch.setattr(commit_mod, "_differs", lambda *a: ["m.py"])
    with pytest.raises(commit_mod.GitError, match="could not restore"):
        commit_mod._restore(repo, head(git, repo), ["m.py"])


GUARD = '[ -n "$INNER" ] && exit 0\nexport INNER=1\n'


def test_hook_makes_its_own_commit_is_stop(make_repo, git, capsys) -> None:
    repo = make_repo({"m.py": M})
    hook(repo, "post-commit", GUARD + "git commit -q --allow-empty --no-verify -m sneaky\n")
    (repo / "m.py").write_text(M_COMMENTED, encoding="utf-8", newline="")
    code, out = commit(capsys, repo, "m.py")
    assert code == 1 and out["status"] == "stop"
    assert git(repo, "log", "-1", "--format=%s").strip() == "sneaky", "history was not touched"


def test_failed_commit_that_moved_head_is_stop(make_repo, git, capsys) -> None:
    repo = make_repo({"m.py": M})
    hook(repo, "pre-commit", GUARD + "git commit -q --allow-empty --no-verify -m sneaky\nexit 1\n")
    (repo / "m.py").write_text(M_COMMENTED, encoding="utf-8", newline="")
    code, out = commit(capsys, repo, "m.py")
    assert code == 1 and out["status"] == "stop" and "HEAD moved" in out["detail"]


# --- backstop ------------------------------------------------------------------------------------


def test_backstop_ok(make_repo, git, commit_files, capsys) -> None:
    repo = make_repo({"m.py": M})
    base = head(git, repo)
    commit_files(repo, {"m.py": M_COMMENTED, "README.md": "docs\n"}, "docs")
    code, out = run(capsys, "backstop", "--repo", str(repo), "--base", base)
    assert code == 0 and out["ok"] and out["status"] == []
    assert [r["path"] for r in out["verify"]] == ["m.py"]


def test_backstop_ignores_attributes_in_unrelated_ignored_dirs(
    make_repo, git, commit_files, capsys
) -> None:
    """An ignored node_modules package's .gitattributes applies to no judged path."""
    repo = make_repo({"m.py": M, ".gitignore": "node_modules/\n"})
    base = head(git, repo)
    commit_files(repo, {"m.py": M_COMMENTED}, "docs")
    pkg = repo / "node_modules" / "pkg"
    pkg.mkdir(parents=True)
    (pkg / ".gitattributes").write_text("* text eol=crlf\n", encoding="utf-8", newline="")
    code, out = run(capsys, "backstop", "--repo", str(repo), "--base", base)
    assert code == 0 and out["ok"], out
    # The same file in a directory that holds a judged path is refused.
    commit_files(repo, {"src/n.py": M}, "add n")
    (repo / "src" / ".gitattributes").write_text("* text eol=crlf\n", encoding="utf-8", newline="")
    with open(repo / ".git" / "info" / "exclude", "a") as fh:
        fh.write("src/.gitattributes\n")
    code, out = run(capsys, "backstop", "--repo", str(repo), "--base", base)
    assert code == 1 and not out["ok"]
    assert any("src/.gitattributes is not tracked" in r["detail"] for r in out["verify"]), out


def test_backstop_catches_code_change(make_repo, git, commit_files, capsys) -> None:
    repo = make_repo({"m.py": M})
    base = head(git, repo)
    commit_files(repo, {"m.py": M_CHANGED}, "oops")
    code, out = run(capsys, "backstop", "--repo", str(repo), "--base", base)
    assert code == 1 and not out["ok"]


def test_backstop_catches_dirty_tree(make_repo, git, capsys) -> None:
    repo = make_repo({"m.py": M})
    (repo / "stray.md").write_text("x\n", encoding="utf-8", newline="")
    code, out = run(capsys, "backstop", "--repo", str(repo), "--base", head(git, repo))
    assert code == 1 and out["status"] == ["?? stray.md"]


@pytest.mark.parametrize(("base", "why"), [("", "empty"), ("nope", "does not name")])
def test_backstop_bad_base_minor6(make_repo, capsys, base, why) -> None:
    repo = make_repo({"m.py": M})
    # The command refuses any --base but the lock's before backstop reads it ...
    code, out = run(capsys, "backstop", "--repo", str(repo), "--base", base)
    assert code == 2 and "not this run's base" in out["_err"], out
    # ... and backstop itself still refuses a bad one.
    with pytest.raises(commit_mod.InputError, match=why):
        commit_mod.backstop(repo, base)


def test_backstop_base_not_ancestor(make_repo, git, commit_files, capsys) -> None:
    repo = make_repo({"m.py": M})
    git(repo, "switch", "-q", "-c", "side")
    side = commit_files(repo, {"s.py": N}, "side")
    git(repo, "switch", "-q", RUN_BRANCH)
    code, out = run(capsys, "backstop", "--repo", str(repo), "--base", side)
    assert code == 2 and "not this run's base" in out["_err"], out
    with pytest.raises(commit_mod.InputError, match="ancestor"):
        commit_mod.backstop(repo, side)


def test_backstop_subdirectory_exit_2(make_repo, git, capsys) -> None:
    repo = make_repo({"a/m.py": M})
    code, _ = run(capsys, "backstop", "--repo", str(repo / "a"), "--base", "HEAD")
    assert code == 2


def test_backstop_runs_as_module(make_repo, git) -> None:
    repo = make_repo({"m.py": M})
    src = Path(__file__).resolve().parents[1] / "src"
    proc = subprocess.run(
        ["python3", "-m", "document_repo", "backstop", "--repo", str(repo), "--base", ""],
        capture_output=True,
        text=True,
        encoding="utf-8",
        env={**os.environ, "PYTHONPATH": str(src)},
    )
    assert proc.returncode == 2 and "Traceback" not in proc.stderr


# --- verify --changed with a bad ref (review-2 Minor 6) ------------------------------------------


@pytest.mark.parametrize(("ref", "why"), [("", "empty"), ("nope", "cannot list changes")])
def test_verify_changed_bad_ref_exit_2(make_repo, capsys, ref, why) -> None:
    repo = make_repo({"m.py": M})
    code = main(["verify", "--repo", str(repo), "--before", ref, "--changed"])
    assert code == 2 and why in capsys.readouterr().err


def test_git_failures_raise_git_error(make_repo) -> None:
    repo = make_repo({"m.py": M})
    with pytest.raises(commit_mod.GitError, match="rev-parse"):
        commit_mod._out(repo, "rev-parse", "--verify", "no-such-ref")
    with pytest.raises(commit_mod.GitError, match="read-tree"):
        commit_mod._differs(repo, "no-such-tree", ["m.py"])


def test_hook_deleting_another_file_is_a_stray(make_repo, capsys) -> None:
    repo = make_repo({"m.py": M, "other.py": N})
    hook(repo, "pre-commit", "rm other.py\n")
    (repo / "m.py").write_text(M_COMMENTED, encoding="utf-8", newline="")
    code, out = commit(capsys, repo, "m.py")
    assert code == 0 and out["strays"] == ["other.py"], out


# --- task-13b review fixes -----------------------------------------------------------------------


def test_no_content_check_refuses_source_edit_i1(make_repo, git, capsys) -> None:
    repo = make_repo({"a/m.py": M, "b/n.py": N})
    pre = head(git, repo)
    (repo / "a/m.py").write_text("x = 999\n", encoding="utf-8", newline="")
    (repo / "b/n.py").write_text(N_COMMENTED, encoding="utf-8", newline="")
    git(repo, "add", "b/n.py")
    code, out = commit(capsys, repo, "a/m.py", ref=None)
    assert code == 2 and "a/m.py" in out["_err"] and "--no-content-check" in out["_err"], out
    assert head(git, repo) == pre
    assert staged(git, repo) == "b/n.py\n", "refused before the index is touched"


def test_no_content_check_refuses_rename_i1(make_repo, git, capsys) -> None:
    repo = make_repo({"a/m.py": M})
    pre = head(git, repo)
    git(repo, "mv", "a/m.py", "a/k.py")
    code, out = commit(capsys, repo, "a/m.py", "a/k.py", ref=None)
    assert code == 2 and "a/k.py" in out["_err"], out
    assert head(git, repo) == pre


def test_no_content_check_refuses_gitlink_i1(make_repo, git, capsys) -> None:
    repo = make_repo({"m.py": M})
    sub = repo / "sub"
    sub.mkdir()
    git(sub, "init", "-q", "-b", "main")
    (sub / "s.txt").write_text("1\n", encoding="utf-8", newline="")
    git(sub, "add", "s.txt")
    git(sub, "commit", "-q", "-m", "one")
    git(repo, "add", "sub")
    git(repo, "commit", "-q", "-m", "add gitlink")
    pre = head(git, repo)
    (sub / "s.txt").write_text("2\n", encoding="utf-8", newline="")
    git(sub, "commit", "-q", "-am", "two")
    code, out = commit(capsys, repo, "sub", ref=None)
    assert code == 2 and "sub" in out["_err"], out
    assert head(git, repo) == pre


def test_no_content_check_ok_detail_says_not_checked_i1(make_repo, capsys) -> None:
    repo = make_repo({"README.md": "old\n"})
    (repo / "README.md").write_text("new\n", encoding="utf-8", newline="")
    code, out = commit(capsys, repo, "README.md", ref=None)
    assert code == 0 and out["status"] == "ok"
    assert out["detail"] == "committed (content not checked: docs only)"


def test_no_content_check_hook_adds_source_under_listed_dir_is_undone_i1(
    make_repo, git, capsys
) -> None:
    repo = make_repo({"docs/a.md": "old\n"})
    pre = head(git, repo)
    hook(repo, "pre-commit", "printf 'x = 1\\n' > docs/x.py\ngit add docs/x.py\n")
    (repo / "docs/a.md").write_text("new\n", encoding="utf-8", newline="")
    code, out = commit(capsys, repo, "docs", ref=None)
    assert code == 1 and out["status"] == "undone", out
    assert "docs/x.py" in out["detail"]
    assert head(git, repo) == pre
    assert (
        not (repo / "docs/x.py").exists()
        and (repo / "docs/a.md").read_text(encoding="utf-8") == "new\n"
    )


def test_corrupt_index_after_commit_is_stop_i2(make_repo, git, capsys) -> None:
    """The reviewer's r/gx: HEAD held x = 9 and the result was exit 2, status error."""
    repo = make_repo({"m.py": M})
    pre = head(git, repo)
    hook(repo, "pre-commit", "printf 'x = 9\\n' > m.py\ngit add m.py\n")
    hook(repo, "post-commit", ": > .git/index\n")
    (repo / "m.py").write_text(M_COMMENTED, encoding="utf-8", newline="")
    code, out = commit(capsys, repo, "m.py")
    assert code == 1 and out["status"] == "stop", out
    assert out["pre"] == pre and out["sha"] and "after git commit ran" in out["detail"]


def test_exception_after_commit_is_stop_and_undone_i2(make_repo, git, capsys, monkeypatch) -> None:
    repo = make_repo({"m.py": M, "other.py": N})
    pre = head(git, repo)
    (repo / "m.py").write_text(M_COMMENTED, encoding="utf-8", newline="")
    (repo / "other.py").write_text(N_COMMENTED, encoding="utf-8", newline="")

    # The precheck runs verify_file; the post-commit proof (committed_proof) is interrupted.
    def flaky(*args: Any, **kwargs: Any) -> Any:
        raise KeyboardInterrupt("killed by the Bash timeout")

    monkeypatch.setattr(commit_mod, "committed_proof", flaky)
    code, out = commit(capsys, repo, "m.py")
    assert code == 1 and out["status"] == "stop", out
    assert "killed by the Bash timeout" in out["detail"] and "undone" in out["detail"]
    assert out["pre"] == pre and out["sha"] != pre
    assert head(git, repo) == pre and staged(git, repo) == ""
    assert (repo / "m.py").read_text(encoding="utf-8") == M, "with a ref the change is dropped"
    assert (repo / "other.py").read_text(encoding="utf-8") == N_COMMENTED


def test_exception_after_failed_commit_is_stop_i2(make_repo, git, capsys, monkeypatch) -> None:
    repo = make_repo({"m.py": M})
    pre = head(git, repo)
    hook(repo, "pre-commit", "exit 1\n")
    (repo / "m.py").write_text(M_COMMENTED, encoding="utf-8", newline="")

    def boom(*args: Any) -> list[str]:
        raise OSError("disk full")

    monkeypatch.setattr(commit_mod, "_restore", boom)
    code, out = commit(capsys, repo, "m.py")
    assert code == 1 and out["status"] == "stop" and "disk full" in out["detail"], out
    assert head(git, repo) == pre and out["pre"] == pre


def test_undo_failure_in_emergency_is_reported_i2(make_repo, git, capsys, monkeypatch) -> None:
    repo = make_repo({"m.py": M})
    (repo / "m.py").write_text(M_COMMENTED, encoding="utf-8", newline="")

    def flaky(*args: Any, **kwargs: Any) -> Any:
        raise RuntimeError("verifier crashed")

    def stuck(*args: Any) -> list[str]:
        raise commit_mod.GitError("could not restore m.py")

    monkeypatch.setattr(commit_mod, "committed_proof", flaky)
    monkeypatch.setattr(commit_mod, "_restore", stuck)
    code, out = commit(capsys, repo, "m.py")
    assert code == 1 and out["status"] == "stop", out
    assert "verifier crashed" in out["detail"] and "could not restore" in out["detail"]


def test_error_before_commit_is_exit_2_status_error_i2(make_repo, git, capsys, monkeypatch) -> None:
    repo = make_repo({"m.py": M})
    pre = head(git, repo)
    (repo / "m.py").write_text(M_COMMENTED, encoding="utf-8", newline="")

    def boom(*args: Any, **kwargs: Any) -> Any:
        raise RuntimeError("verifier crashed")

    monkeypatch.setattr(commit_mod, "verify_file", boom)
    code, out = commit(capsys, repo, "m.py")
    assert code == 2 and out["status"] == "error" and "nothing was committed" in out["detail"]
    assert head(git, repo) == pre


def test_emit_non_utf8_text_minor1(capsysbinary) -> None:
    from document_repo.cli import emit

    # "\udcff" is what os.fsdecode(b"\xff") gives on POSIX; written out so it runs on Windows too,
    # where the file system encoding has no surrogateescape and that call raises.
    emit({"p": "\udcff.md"})
    assert b'"\xff.md"' in capsysbinary.readouterr().out


def test_emit_non_utf8_text_to_file_minor1(tmp_path) -> None:
    from document_repo.cli import emit

    emit({"p": "\udcff.md"}, tmp_path / "o.json")
    assert b'"\xff.md"' in (tmp_path / "o.json").read_bytes()


@pytest.mark.skipif(
    sys.platform == "win32",
    reason="a non-UTF-8 path cannot be a Windows command-line argument: the command line is "
    "UTF-16, so the lone surrogate fails in CreateProcess before git or the tool sees it",
)
def test_non_utf8_path_deletion_reports_json_minor1(make_repo, git, capsysbinary) -> None:
    repo = make_repo({"keep.md": "k\n"})
    blob = git(repo, "hash-object", "-w", "keep.md").strip()
    name = b"\xff.md"
    subprocess.run(
        [b"git", b"-C", os.fsencode(repo), b"update-index", b"--add", b"--cacheinfo"]
        + [b"100644," + blob.encode() + b"," + name],
        check=True,
    )
    git(repo, "commit", "-q", "-m", "odd name")
    pre = head(git, repo)
    code = main(
        with_run_dir(
            ["commit", "--repo", str(repo), "--no-content-check", "-m", "del", "--"]
            + [os.fsdecode(name)]
        )
    )
    out = json.loads(capsysbinary.readouterr().out.decode("utf-8", "surrogateescape"))
    assert code == 0 and out["status"] == "ok" and out["paths"] == [os.fsdecode(name)], out
    assert git(repo, "rev-parse", "HEAD~1").strip() == pre


def test_backstop_git_failure_exit_2_minor2(make_repo, git, capsys, monkeypatch) -> None:
    repo = make_repo({"m.py": M})

    def boom(*args: Any) -> list[str]:
        raise subprocess.CalledProcessError(128, ["git", "diff"], stderr=b"fatal: index corrupt")

    monkeypatch.setattr(commit_mod, "changed_files", boom)
    code, out = run(capsys, "backstop", "--repo", str(repo), "--base", head(git, repo))
    assert code == 2 and "index corrupt" in out["_err"], out


def test_backstop_corrupt_index_exit_2_minor2(make_repo, git, capsys) -> None:
    repo = make_repo({"m.py": M})
    (repo / ".git" / "index").write_bytes(b"")
    code, out = run(capsys, "backstop", "--repo", str(repo), "--base", head(git, repo))
    assert code == 2 and "backstop:" in out["_err"], out


@needs_symlinks
def test_path_through_in_repo_symlink_exit_2_minor3(make_repo, git, capsys) -> None:
    repo = make_repo({"b/n.py": N, "a/m.py": M})
    (repo / "a/bl").symlink_to("../b")
    git(repo, "add", "a/bl")
    git(repo, "commit", "-q", "-m", "link")
    (repo / "b/n.py").write_text(N_COMMENTED, encoding="utf-8", newline="")
    code, out = commit(capsys, repo, "a/bl/n.py")
    assert code == 2 and "symlink" in out["_err"], out


def test_path_inside_submodule_exit_2_minor3(make_repo, git, capsys) -> None:
    repo = make_repo({"m.py": M})
    sub = repo / "sub"
    (sub / "a").mkdir(parents=True)
    git(sub, "init", "-q", "-b", "main")
    (sub / "a/m.py").write_text(M, encoding="utf-8", newline="")
    git(sub, "add", "a/m.py")
    git(sub, "commit", "-q", "-m", "one")
    git(repo, "add", "sub")
    git(repo, "commit", "-q", "-m", "add gitlink")
    (sub / "a/m.py").write_text(M_COMMENTED, encoding="utf-8", newline="")
    code, out = commit(capsys, repo, "sub/a/m.py")
    assert code == 2 and "sub/a/m.py" in out["_err"], out


def test_case_mismatched_path_exit_2_minor3(make_repo, capsys) -> None:
    repo = make_repo({"a/m.py": M})
    (repo / "a/m.py").write_text(M_COMMENTED, encoding="utf-8", newline="")
    code, out = commit(capsys, repo, "A/M.py")
    assert code == 2, out


def test_directory_git_knows_nothing_under_exit_2_minor3(make_repo, capsys) -> None:
    repo = make_repo({".gitignore": "*.log\n", "m.py": M})
    (repo / "logs").mkdir()
    (repo / "logs/x.log").write_text("log\n", encoding="utf-8", newline="")
    code, out = commit(capsys, repo, "logs", ref=None)
    assert code == 2 and "git knows no file" in out["_err"], out


def test_nfd_spelling_of_a_path_commits_minor4(make_repo, git, capsys) -> None:
    import unicodedata

    repo = make_repo({"keep.md": "k\n"})
    nfd = unicodedata.normalize("NFD", "café.md")
    (repo / nfd).write_text("docs\n", encoding="utf-8", newline="")
    code, out = commit(capsys, repo, nfd, ref=None)
    assert code == 0 and out["status"] == "ok", out
    assert len(out["paths"]) == 1
    assert unicodedata.normalize("NFC", out["paths"][0]) == "café.md"


def test_verify_against_must_be_an_ancestor_minor5(make_repo, git, commit_files, capsys) -> None:
    repo = make_repo({"m.py": M})
    git(repo, "switch", "-q", "-c", "side")
    side = commit_files(repo, {"m.py": "x = 7\n"}, "side")
    git(repo, "switch", "-q", RUN_BRANCH)
    pre = head(git, repo)
    (repo / "m.py").write_text("x = 7\n", encoding="utf-8", newline="")
    code, out = commit(capsys, repo, "m.py", ref=side)
    assert code == 2 and "ancestor" in out["_err"], out
    assert head(git, repo) == pre


def test_stop_reports_the_old_head_minor6(make_repo, git, capsys) -> None:
    repo = make_repo({"m.py": M})
    pre = head(git, repo)
    hook(repo, "post-commit", GUARD + "git commit -q --allow-empty --no-verify -m sneaky\n")
    (repo / "m.py").write_text(M_COMMENTED, encoding="utf-8", newline="")
    code, out = commit(capsys, repo, "m.py")
    assert code == 1 and out["status"] == "stop" and out["pre"] == pre, out


def test_directory_deletion_is_staged_minor10(make_repo, git, capsys) -> None:
    repo = make_repo({"docs/old.md": "x\n", "docs/new.md": "y\n"})
    (repo / "docs/old.md").unlink()
    (repo / "docs/new.md").write_text("z\n", encoding="utf-8", newline="")
    code, out = commit(capsys, repo, "docs", ref=None)
    assert code == 0 and out["paths"] == ["docs/new.md", "docs/old.md"], out
    assert git(repo, "ls-files", "docs") == "docs/new.md\n"


def test_exception_with_foreign_commit_on_head_leaves_history_i2(
    make_repo, git, capsys, monkeypatch
) -> None:
    repo = make_repo({"m.py": M})
    pre = head(git, repo)
    hook(repo, "post-commit", GUARD + "git commit -q --allow-empty --no-verify -m sneaky\n")
    (repo / "m.py").write_text(M_COMMENTED, encoding="utf-8", newline="")

    def boom(*args: Any) -> Any:
        raise RuntimeError("checks crashed")

    monkeypatch.setattr(commit_mod, "_after_commit", boom)
    code, out = commit(capsys, repo, "m.py")
    assert code == 1 and out["status"] == "stop" and "history was not touched" in out["detail"]
    assert out["pre"] == pre and git(repo, "log", "-1", "--format=%s").strip() == "sneaky"


# --- task-13b review 2 fixes ---------------------------------------------------------------------


def test_wrong_case_directory_untracked_doc_is_refused_not_deleted_r2i1(
    make_repo, git, capsys
) -> None:
    """On a case-insensitive filesystem ``A/new.md`` opens ``a/new.md``; the undo used to delete
    it. On a case-sensitive one the path does not exist. Either way: exit 2, file kept."""
    repo = make_repo({"a/m.py": M})
    pre = head(git, repo)
    (repo / "a/new.md").write_text("new docs\n", encoding="utf-8", newline="")
    code, out = commit(capsys, repo, "A/new.md", ref=None)
    assert code == 2, out
    assert (repo / "a/new.md").read_text(encoding="utf-8") == "new docs\n"
    assert head(git, repo) == pre and staged(git, repo) == ""


def test_wrong_case_directory_tracked_doc_is_refused_r2i1(make_repo, git, capsys) -> None:
    repo = make_repo({"a/doc.md": "old\n"})
    (repo / "a/doc.md").write_text("new\n", encoding="utf-8", newline="")
    code, out = commit(capsys, repo, "A/doc.md", ref=None)
    assert code == 2, out
    assert (repo / "a/doc.md").read_text(encoding="utf-8") == "new\n"
    assert git(repo, "status", "--porcelain") == " M a/doc.md\n"


def test_wrong_case_directory_ref_mode_is_refused_r2i1(make_repo, git, capsys) -> None:
    repo = make_repo({"a/m.py": M})
    (repo / "a/m.py").write_text(M_COMMENTED, encoding="utf-8", newline="")
    code, out = commit(capsys, repo, "A/m.py")
    assert code == 2, out
    assert (repo / "a/m.py").read_text(encoding="utf-8") == M_COMMENTED


def test_on_disk_spelling_mismatch_message_r2i1(make_repo, monkeypatch) -> None:
    """The spelling check itself, independent of the filesystem's case rules."""
    repo = make_repo({"a/m.py": M})
    real_listdir = os.listdir
    monkeypatch.setattr(
        commit_mod.os, "listdir", lambda p: ["A" if n == "a" else n for n in real_listdir(p)]
    )
    with pytest.raises(commit_mod.InputError, match="spelled differently on disk"):
        commit_mod.normalize_paths(repo, ["a/m.py"])


def test_restore_never_unlinks_a_misspelled_path_r2i1(make_repo, git, monkeypatch) -> None:
    repo = make_repo({"keep.md": "k\n"})
    (repo / "a").mkdir()
    (repo / "a/new.md").write_text("x\n", encoding="utf-8", newline="")
    real_listdir = os.listdir
    monkeypatch.setattr(
        commit_mod.os, "listdir", lambda p: ["A" if n == "a" else n for n in real_listdir(p)]
    )
    with pytest.raises(commit_mod.GitError, match="spelled differently"):
        commit_mod._restore(repo, head(git, repo), ["a"])
    assert (repo / "a/new.md").exists()


def test_undo_os_error_reports_the_bad_commit_r2m1(make_repo, git, capsys, monkeypatch) -> None:
    repo = make_repo({"m.py": M})
    pre = head(git, repo)
    hook(repo, "pre-commit", "printf 'x = 9\\n' > m.py\ngit add m.py\n")
    (repo / "m.py").write_text(M_COMMENTED, encoding="utf-8", newline="")

    def fail(*args: Any) -> list[str]:
        raise PermissionError("c is read-only")

    monkeypatch.setattr(commit_mod, "_restore", fail)
    code, out = commit(capsys, repo, "m.py")
    assert code == 1 and out["status"] == "stop", out
    assert out["sha"] and out["sha"] != pre and out["pre"] == pre
    assert "was undone" in out["detail"] and "c is read-only" in out["detail"]
    assert "nothing was committed" not in out["detail"]


def test_interrupt_during_git_commit_is_stop_r2m4(make_repo, git, capsys, monkeypatch) -> None:
    repo = make_repo({"m.py": M})
    pre = head(git, repo)
    (repo / "m.py").write_text(M_COMMENTED, encoding="utf-8", newline="")
    real = commit_mod._run

    def interrupted(top: Path, *args: str, **kw: Any) -> Any:
        proc = real(top, *args, **kw)
        if args[0] == "commit":
            raise KeyboardInterrupt("Ctrl-C after the commit landed")
        return proc

    monkeypatch.setattr(commit_mod, "_run", interrupted)
    code, out = commit(capsys, repo, "m.py")
    assert code == 1 and out["status"] == "stop", out
    assert "was undone" in out["detail"] and head(git, repo) == pre


def test_misspelled_stops_at_a_non_directory_r2i1(make_repo) -> None:
    repo = make_repo({"m.py": M})
    assert commit_mod._misspelled(repo, "m.py/x", precompose=False) is None


def test_undo_failure_before_reset_says_head_may_hold_it_r2m1(
    make_repo, git, capsys, monkeypatch
) -> None:
    repo = make_repo({"m.py": M})
    hook(repo, "pre-commit", "printf 'x = 9\\n' > m.py\ngit add m.py\n")
    (repo / "m.py").write_text(M_COMMENTED, encoding="utf-8", newline="")
    real_resolve = commit_mod._resolve_commit

    def fail(*args: Any) -> list[str]:
        def broken(*a: Any) -> str:
            raise commit_mod.GitError("HEAD unreadable")

        monkeypatch.setattr(commit_mod, "_resolve_commit", broken)
        raise OSError("reset failed")

    monkeypatch.setattr(commit_mod, "_take_back", fail)
    code, out = commit(capsys, repo, "m.py")
    monkeypatch.setattr(commit_mod, "_resolve_commit", real_resolve)
    assert code == 1 and out["status"] == "stop", out
    assert "may be on HEAD" in out["detail"] and "reset failed" in out["detail"]


# --- round 3: a hook that reformats the explorer's JSON ------------------------------------------

#: This Python as a hook (a ``sh`` script) can run it: forward slashes, quoted. A bare Windows
#: path loses every backslash to the shell.
PY = shlex.quote(Path(sys.executable).as_posix())

REFORMAT_JSON = (
    "for f in $(git diff --cached --name-only --diff-filter=AM | grep '\\.json$'); do\n"
    f'  {PY} -c "import json,sys;p=sys.argv[1];d=json.load(open(p));'
    'open(p,\'w\').write(json.dumps(d,indent=4)+\'\\n\')" "$f"; git add "$f"\n'
    "done\n"
)


def _built_explorer(repo: Path) -> None:
    from document_repo.build import TEMPLATE_DIR, install_template, write_explorer_data

    fixture = Path(__file__).parent / "fixtures" / "sample_model.json"
    install_template(TEMPLATE_DIR, repo / "explorer")
    write_explorer_data(json.loads(fixture.read_text(encoding="utf-8")), repo / "explorer" / "data")


def test_a_hook_that_reformats_json_keeps_the_explorer_ours(make_repo, git, capsys) -> None:
    # r3/hk: lint-staged / pretty-format-json re-indents model.json and state.json.
    repo = make_repo({"main.py": "x = 1\n"})
    hook(repo, "pre-commit", REFORMAT_JSON)
    _built_explorer(repo)
    code, out = commit(capsys, repo, "explorer", ref=None)
    assert code == 0 and out["status"] == "ok", out
    assert b"    " in (repo / "explorer/data/state.json").read_bytes(), "the hook did run"
    # git commit --only leaves the pre-hook bytes in the index; the commit resets it to HEAD.
    assert git(repo, "status", "--porcelain", "-uall") == ""


def test_undone_names_the_ownership_failure(make_repo, git, capsys) -> None:
    # A hook that changes the model's content: the app files are not the problem, the marker is.
    repo = make_repo({"main.py": "x = 1\n"})
    hook(
        repo,
        "pre-commit",
        f"{PY} -c \"import json;p='explorer/data/model.json';d=json.load(open(p));"
        "d['meta']['generated_at']='x';open(p,'w').write(json.dumps(d))\"\n"
        "git add explorer/data/model.json\n",
    )
    _built_explorer(repo)
    pre = head(git, repo)
    code, out = commit(capsys, repo, "explorer", ref=None)
    assert code == 1 and out["status"] == "undone", out
    assert "no longer reads as one a build made" in out["detail"], out["detail"]
    assert "explorer/data/model.json" in out["detail"]
    assert head(git, repo) == pre


def test_a_failed_index_reset_after_the_commit_is_reported_not_raised(
    make_repo, git, capsys, monkeypatch
) -> None:
    repo = make_repo({"README.md": "old\n"})
    (repo / "README.md").write_text("new\n", encoding="utf-8", newline="")
    real = commit_mod._out
    calls = {"reset": 0}

    def flaky(top, *args):
        if args == ("reset", "-q"):
            calls["reset"] += 1
            if calls["reset"] > 1:  # the first empties the index before staging
                raise commit_mod.GitError("git reset -q failed: index.lock exists")
        return real(top, *args)

    monkeypatch.setattr(commit_mod, "_out", flaky)
    code, out = commit(capsys, repo, "README.md", ref=None)
    assert code == 0 and out["status"] == "ok", out
    assert "index could not be reset" in out["detail"], out["detail"]


# --- acceptance fix 1: ignored files under a listed directory ------------------------------------
#
# open-brain's .gitignore has ``data/``. ``git add -- explorer`` skipped explorer/data/*, the
# commit said ``ok``, and the branch held an explorer with no data. The commit now refuses first.


def _snapshot(git: Callable[..., str], repo: Path) -> tuple[str, str, str]:
    """HEAD, the index (modes, shas, paths) and the work tree: what a refusal must not change."""
    return (
        head(git, repo),
        git(repo, "ls-files", "-s"),
        git(repo, "status", "--porcelain", "-uall", "--ignored"),
    )


def _ignoring_data(repo_files: dict | None = None, rule: str = "data/\n") -> dict:
    return {".gitignore": rule, "main.py": M, **(repo_files or {})}


def test_a_commit_that_would_drop_ignored_explorer_data_is_refused(make_repo, git, capsys) -> None:
    repo = make_repo(_ignoring_data())
    _built_explorer(repo)
    (repo / "main.py").write_text(M_CHANGED, encoding="utf-8", newline="")
    git(repo, "add", "main.py")  # someone else's staged work: a refusal must leave it staged
    before = _snapshot(git, repo)
    code, out = commit(capsys, repo, "explorer", ref=None)
    err = out["_err"]
    assert code == 2 and "status" not in out, out
    for name in ("model.json", "model.js", "state.json"):
        assert f"explorer/data/{name} (.gitignore:1:data/)" in err, err
    assert "ignored by git" in err and "left out of the commit" in err, err
    assert (
        "negation rule" in err and "`!explorer/data/`" in err and "keep the directory local" in err
    )
    assert _snapshot(git, repo) == before
    assert staged(git, repo) == "main.py\n"


def test_a_negation_rule_lets_the_whole_explorer_commit(make_repo, git, capsys) -> None:
    repo = make_repo(_ignoring_data(rule="data/\n!explorer/data/\n"))
    _built_explorer(repo)
    code, out = commit(capsys, repo, "explorer", ref=None)
    assert code == 0 and out["status"] == "ok", out
    for name in ("model.json", "model.js", "state.json"):
        assert f"explorer/data/{name}" in out["paths"], out["paths"]
    assert git(repo, "ls-files", "explorer/data").split() == [
        "explorer/data/model.js",
        "explorer/data/model.json",
        "explorer/data/state.json",
    ]
    assert git(repo, "status", "--porcelain", "-uall") == ""


def test_ignored_build_output_in_the_template_is_refused_too(make_repo, git, capsys) -> None:
    # The template holds explorer/vendor/. A ``vendor/`` rule drops it, and ``vendor`` is a
    # directory the inventory skips, but this is the skill's own output: it must be carried.
    repo = make_repo(_ignoring_data(rule="vendor/\n"))
    _built_explorer(repo)
    pre = head(git, repo)
    code, out = commit(capsys, repo, "explorer", ref=None)
    err = out["_err"]
    assert code == 2, out
    assert "explorer/vendor/mermaid.min.js (.gitignore:1:vendor/)" in err, err
    assert "explorer/vendor/README.md (.gitignore:1:vendor/)" in err, err
    assert head(git, repo) == pre and staged(git, repo) == ""


@pytest.mark.parametrize(
    "files",
    [
        {"explorer/.DS_Store": "x", "explorer/data/.DS_Store": "x"},
        {"explorer/__pycache__/x.pyc": "x", "explorer/data/helper.pyc": "x"},
        {"explorer/node_modules/pkg/index.js": "x", "explorer/node_modules/pkg/README.md": "x"},
        {"explorer/data/.model.json.swp": "x", "explorer/index.html~": "x"},
        {"explorer/dist/bundle.js": "x", "explorer/.venv/lib/README.md": "x"},
    ],
)
def test_ignored_junk_under_a_listed_directory_does_not_stop_the_commit(
    make_repo, git, capsys, files: dict
) -> None:
    rules = ".DS_Store\n__pycache__/\n*.pyc\nnode_modules/\n*.swp\n*~\ndist/\n.venv/\n"
    repo = make_repo(_ignoring_data(rule=rules))
    _built_explorer(repo)
    _put(repo, files)
    code, out = commit(capsys, repo, "explorer", ref=None)
    assert code == 0 and out["status"] == "ok", out
    tracked = git(repo, "ls-files").split("\n")
    assert not [p for p in tracked if p in files], tracked


def test_ignored_markdown_in_a_dependency_directory_is_junk(make_repo, git, capsys) -> None:
    # A docs site keeps its dependencies under docs/: hundreds of READMEs, none of them ours.
    repo = make_repo({".gitignore": "node_modules/\n", "main.py": M})
    _put(repo, {"docs/guide.md": "# g\n", "docs/node_modules/x/README.md": "# x\n"})
    code, out = commit(capsys, repo, "docs", ref=None)
    assert code == 0 and out["paths"] == ["docs/guide.md"], out


def test_an_ignored_readme_under_a_listed_docs_directory_is_refused(make_repo, git, capsys) -> None:
    repo = make_repo({".gitignore": "internal/\n", "main.py": M})
    _put(repo, {"docs/guide.md": "# g\n", "docs/internal/README.md": "# i\n"})
    before = _snapshot(git, repo)
    code, out = commit(capsys, repo, "docs", ref=None)
    err = out["_err"]
    assert code == 2 and "docs/internal/README.md (.gitignore:1:internal/)" in err, out
    assert "docs/guide.md" not in err, "only the files left out are named"
    assert _snapshot(git, repo) == before


def test_the_directory_you_list_is_not_judged_by_its_own_name(make_repo, git, capsys) -> None:
    # ``vendor`` is above the listed root, so it is not a dependency directory under it.
    repo = make_repo({".gitignore": "private/\n", "main.py": M})
    _put(repo, {"vendor/docs/guide.md": "# g\n", "vendor/docs/private/README.md": "# p\n"})
    code, out = commit(capsys, repo, "vendor/docs", ref=None)
    assert code == 2 and "vendor/docs/private/README.md" in out["_err"], out


@pytest.mark.parametrize(
    "where,rule,source",
    [
        (".gitignore", "NOTES.md\n", ".gitignore:1:NOTES.md"),
        ("docs/.gitignore", "NOTES.md\n", "docs/.gitignore:1:NOTES.md"),
        (".git/info/exclude", "# local\nNOTES.md\n", ".git/info/exclude:2:NOTES.md"),
    ],
)
def test_the_refusal_names_the_file_line_and_pattern_of_the_rule(
    make_repo, capsys, where: str, rule: str, source: str
) -> None:
    files = {"main.py": M, "docs/guide.md": "# g\n"}
    if not where.startswith(".git/"):
        files[where] = rule  # a tracked rule file is not a change under docs/
    repo = make_repo(files)
    if where.startswith(".git/"):
        (repo / where).write_text(rule, encoding="utf-8", newline="")
    _put(repo, {"docs/guide.md": "# g2\n", "docs/NOTES.md": "# n\n"})
    code, out = commit(capsys, repo, "docs", ref=None)
    assert code == 2 and f"docs/NOTES.md ({source})" in out["_err"], out


def test_a_global_excludes_file_is_honoured(make_repo, git, capsys, tmp_path) -> None:
    exclude = tmp_path / "global-ignore"
    exclude.write_text("data/\n", encoding="utf-8", newline="")
    repo = make_repo({"main.py": M})
    git(repo, "config", "core.excludesFile", str(exclude))
    _built_explorer(repo)
    code, out = commit(capsys, repo, "explorer", ref=None)
    assert code == 2 and f"explorer/data/state.json ({exclude}:1:data/)" in out["_err"], out


def test_a_tracked_file_that_matches_a_rule_is_not_left_out(make_repo, git, capsys) -> None:
    # Git keeps tracking a file that matches an ignore rule: only untracked ones are dropped.
    repo = make_repo(_ignoring_data())
    _put(repo, {"docs/data/old.md": "old\n"})
    git(repo, "add", "-f", "docs/data/old.md")
    git(repo, "commit", "-q", "-m", "force-added")
    (repo / "docs/data/old.md").write_text("new\n", encoding="utf-8", newline="")
    code, out = commit(capsys, repo, "docs", ref=None)
    assert code == 0 and out["paths"] == ["docs/data/old.md"], out


def test_an_ignored_source_file_is_not_the_skills_to_carry(make_repo, git, capsys) -> None:
    # The inventory never lists an ignored file, so the skill never comments one: a local
    # settings file or a virtualenv under a module is not work the commit would lose. Only
    # Markdown and the skill's own explorer output are expected in a commit (``is_exempt``).
    repo = make_repo({".gitignore": "local_settings.py\nenv/\n", "src/m.py": M})
    _put(repo, {"src/local_settings.py": "SECRET = 1\n", "src/env/lib/site.py": "x = 1\n"})
    (repo / "src/m.py").write_text(M_COMMENTED, encoding="utf-8", newline="")
    code, out = commit(capsys, repo, "src")
    assert code == 0 and out["paths"] == ["src/m.py"], out


def test_a_long_list_of_ignored_files_is_cut_and_counted(make_repo, git, capsys) -> None:
    extra = 5
    total = commit_mod.IGNORED_SHOWN + extra
    repo = make_repo({".gitignore": "gen/\n", "main.py": M})
    _put(repo, {"docs/guide.md": "# g\n"})
    _put(repo, {f"docs/gen/{i:03}.md": "# x\n" for i in range(total)})
    code, out = commit(capsys, repo, "docs", ref=None)
    err = out["_err"]
    assert code == 2, out
    assert err.count(".md (.gitignore:1:gen/)") == commit_mod.IGNORED_SHOWN, err
    assert f"and {extra} more" in err, err


def test_nested_listed_directories_count_each_ignored_file_once(make_repo, git, capsys) -> None:
    repo = make_repo({".gitignore": "gen/\n", "main.py": M})
    _put(repo, {"docs/sub/a.md": "# a\n", "docs/sub/gen/x.md": "# x\n"})
    code, out = commit(capsys, repo, "docs", "docs/sub", ref=None)
    err = out["_err"]
    assert code == 2 and err.count("docs/sub/gen/x.md") == 1, err
    assert "more" not in err, err


def test_listing_only_files_never_asks_git_about_ignored_files(
    make_repo, git, capsys, monkeypatch
) -> None:
    def boom(top: Path, *args: str) -> Any:
        raise AssertionError(f"unexpected scan: {args}")

    repo = make_repo(_ignoring_data({"a/m.py": M}))
    (repo / "a/m.py").write_text(M_COMMENTED, encoding="utf-8", newline="")
    monkeypatch.setattr(commit_mod, "_stream", boom)
    code, out = commit(capsys, repo, "a/m.py")
    assert code == 0 and out["status"] == "ok", out


def test_a_git_failure_while_looking_for_ignored_files_commits_nothing(
    make_repo, git, capsys, monkeypatch
) -> None:
    def fail(top: Path, *args: str) -> Any:
        raise commit_mod.GitError("git ls-files failed: index file corrupt")
        yield  # pragma: no cover - makes this a generator, like the real one

    repo = make_repo(_ignoring_data())
    _built_explorer(repo)
    (repo / "main.py").write_text(M_CHANGED, encoding="utf-8", newline="")
    git(repo, "add", "main.py")
    before = _snapshot(git, repo)
    monkeypatch.setattr(commit_mod, "_stream", fail)
    code, out = commit(capsys, repo, "explorer", ref=None)
    assert code == 2 and out["status"] == "error", out
    assert "nothing was committed" in out["detail"] and "index file corrupt" in out["detail"]
    assert _snapshot(git, repo) == before


# The streaming reader. It runs git, so each edge is built with a stand-in for the runner's
# stream: a real ``git`` process whose stdout is a fixed payload (``git`` itself is replaced by
# a script through ``gitrun._popen``).


def _printf(
    monkeypatch: pytest.MonkeyPatch, payload: bytes, code: int = 0, err: str = "", body: str = ""
) -> None:
    script = (
        "import sys; sys.stdout.buffer.write(%r); sys.stdout.buffer.flush(); "
        "sys.stderr.write(%r); sys.exit(%d)" % (payload, err, code)
    )
    real = gitrun._popen

    def popen(argv: list[str], **kwargs: Any) -> Any:
        return real([sys.executable, "-c", body or script], **kwargs)

    monkeypatch.setattr(gitrun, "_popen", popen)


def test_stream_yields_each_nul_separated_path(monkeypatch, tmp_path) -> None:
    _printf(monkeypatch, b"a/b.md\0c d.md\0\0e.md\0")
    assert list(commit_mod._stream(tmp_path, "ls-files")) == ["a/b.md", "c d.md", "e.md"]


def test_stream_joins_a_path_split_across_reads(monkeypatch, tmp_path) -> None:
    monkeypatch.setattr(commit_mod, "_CHUNK", 3)
    _printf(monkeypatch, "dir/ünï.md\0second.md\0".encode())
    assert list(commit_mod._stream(tmp_path, "ls-files")) == ["dir/ünï.md", "second.md"]


def test_stream_keeps_a_last_path_that_has_no_terminator(monkeypatch, tmp_path) -> None:
    _printf(monkeypatch, b"a.md\0b.md")
    assert list(commit_mod._stream(tmp_path, "ls-files")) == ["a.md", "b.md"]


def test_stream_keeps_bytes_that_are_not_utf8(monkeypatch, tmp_path) -> None:
    _printf(monkeypatch, b"a\xffb.md\0")
    (got,) = commit_mod._stream(tmp_path, "ls-files")
    assert got.encode("utf-8", "surrogateescape") == b"a\xffb.md"


def test_stream_raises_when_git_fails_so_a_short_list_never_reads_as_complete(
    monkeypatch, tmp_path
) -> None:
    _printf(monkeypatch, b"a.md\0", code=128, err="fatal: boom")
    with pytest.raises(commit_mod.GitError, match="boom"):
        list(commit_mod._stream(tmp_path, "ls-files"))


def test_stream_stops_the_command_when_the_reader_stops(monkeypatch, tmp_path) -> None:
    script = "import sys,time\nwhile True: sys.stdout.write('a\\0'*5000); sys.stdout.flush()\n"
    _printf(monkeypatch, b"", body=script)
    gen = commit_mod._stream(tmp_path, "ls-files")
    assert next(gen) == "a"
    gen.close()  # must not hang: the tree is killed when the reader stops


def test_stream_that_outlives_the_timeout_is_a_timeout_not_a_short_list(
    monkeypatch, tmp_path
) -> None:
    monkeypatch.setattr(gitrun, "READ_TIMEOUT", 1)
    script = "import sys,time\nsys.stdout.write('a\\0'); sys.stdout.flush(); time.sleep(30)\n"
    _printf(monkeypatch, b"", body=script)
    with pytest.raises(commit_mod.GitTimeout):
        list(commit_mod._stream(tmp_path, "ls-files"))


# ignore_rules: the rule git names for each path, negations left out.


def test_ignore_rules_names_source_line_and_pattern(make_repo) -> None:
    repo = make_repo({".gitignore": "# c\n*.log\n!keep.log\ndata/\n", "x.py": M})
    got = commit_mod.ignore_rules(
        repo, ["a.log", "keep.log", "x.py", "explorer/data/state.json", "gone/none.log"]
    )
    assert got == {
        "a.log": ".gitignore:2:*.log",
        "explorer/data/state.json": ".gitignore:4:data/",
        "gone/none.log": ".gitignore:2:*.log",
    }


def test_ignore_rules_with_no_paths_runs_nothing(tmp_path) -> None:
    assert commit_mod.ignore_rules(tmp_path / "not-a-repo", []) == {}


def test_ignore_rules_fails_loudly_when_git_does(tmp_path) -> None:
    with pytest.raises(commit_mod.GitError, match="check-ignore"):
        commit_mod.ignore_rules(tmp_path, ["a.md"])


def test_left_out_drops_paths_git_tracks(make_repo, git) -> None:
    repo = make_repo(_ignoring_data())
    _put(repo, {"explorer/data/state.json": "{}\n"})
    git(repo, "add", "-f", "explorer/data/state.json")
    paths = ["explorer/data/state.json", "explorer/data/model.js"]
    assert commit_mod.ignore_rules(repo, paths).keys() == set(paths)
    assert commit_mod.left_out(repo, paths) == {"explorer/data/model.js": ".gitignore:1:data/"}


def test_left_out_is_empty_when_nothing_is_ignored(make_repo) -> None:
    repo = make_repo({"main.py": M})
    assert commit_mod.left_out(repo, ["explorer/data/state.json"]) == {}


# --- fix round 1: the negation line the refusal suggests must work -----------------------------

NEGATION = re.compile(r"\(`(?P<line>![^`]+)` in `(?P<where>[^`]+)`\)")


def _suggestion(err: str) -> tuple[str, str]:
    found = NEGATION.search(err)
    assert found, f"no negation line in: {err}"
    return found["line"], found["where"]


@pytest.mark.parametrize(
    "rule_file,rule,left_out_path,expected",
    [
        # a directory rule: re-include the directory, not the file
        (".gitignore", "internal/\n", "docs/internal/README.md", ("!docs/internal/", ".gitignore")),
        # a file rule: re-include the file. ``!docs/`` would do nothing for ``NOTES.md``
        (".gitignore", "NOTES.md\n", "docs/NOTES.md", ("!docs/NOTES.md", ".gitignore")),
        # the rule sits in docs/.gitignore, so the line is relative to docs/
        ("docs/.gitignore", "NOTES.md\n", "docs/NOTES.md", ("!NOTES.md", "docs/.gitignore")),
        ("docs/.gitignore", "gen/\n", "docs/gen/a/b.md", ("!gen/", "docs/.gitignore")),
        # a deep file under an ignored directory: the directory is what to re-include
        (".gitignore", "internal/\n", "docs/internal/a/b.md", ("!docs/internal/", ".gitignore")),
        # a glob that names directories
        (".gitignore", "int*/\n", "docs/internal/a.md", ("!docs/internal/", ".gitignore")),
        # info/exclude is read relative to the repository root
        (
            ".git/info/exclude",
            "NOTES.md\n",
            "docs/NOTES.md",
            ("!docs/NOTES.md", ".git/info/exclude"),
        ),
    ],
)
def test_the_suggested_negation_line_is_the_one_that_works(
    make_repo,
    git,
    capsys,
    rule_file: str,
    rule: str,
    left_out_path: str,
    expected: tuple[str, str],
) -> None:
    # The ignored file is written before ``add -A``, which skips it: it stays untracked.
    repo = make_repo(
        {"main.py": M, "docs/guide.md": "# g\n", rule_file: rule, left_out_path: "# x\n"}
    )
    (repo / "docs/guide.md").write_text("# g2\n", encoding="utf-8", newline="")
    code, out = commit(capsys, repo, "docs", ref=None)
    assert code == 2, out
    assert _suggestion(out["_err"]) == expected, out["_err"]
    # Do what it says: append the line after the rule, in that file. The commit then goes through.
    line, where = _suggestion(out["_err"])
    with open(repo / where, "a", encoding="utf-8") as fh:
        fh.write(line + "\n")
    if where.startswith("docs/"):  # a rule file under docs/ is itself a change to commit first
        git(repo, "add", where)
        git(repo, "commit", "-q", "-m", "negate")
    code, out = commit(capsys, repo, "docs", ref=None)
    assert code == 0 and left_out_path in out["paths"], out


def test_no_negation_is_suggested_when_git_names_no_rule(
    make_repo, git, capsys, monkeypatch
) -> None:
    repo = make_repo({".gitignore": "internal/\n", "main.py": M})
    _put(repo, {"docs/guide.md": "# g\n", "docs/internal/README.md": "# i\n"})
    monkeypatch.setattr(commit_mod, "ignore_rules", lambda top, paths: {})
    code, out = commit(capsys, repo, "docs", ref=None)
    err = out["_err"]
    assert code == 2 and "docs/internal/README.md (rule not found)" in err, err
    assert "`!" not in err and "negation rule" in err and "keep the directory local" in err


# --- fix round 1: small helpers ------------------------------------------------------------------


def test_tracked_paths_lists_only_what_the_index_holds(make_repo, git) -> None:
    repo = make_repo({"a.md": "a\n", "b/c.md": "c\n"})
    got = commit_mod.tracked_paths(repo, ["a.md", "b/c.md", "b", "nope.md", "a.md.bak"])
    assert got == {"a.md", "b/c.md"}
    assert commit_mod.tracked_paths(repo, []) == set()


def test_tracked_paths_reads_the_index_not_the_work_tree(make_repo, git) -> None:
    repo = make_repo({"a.md": "a\n"})
    (repo / "a.md").unlink()
    assert commit_mod.tracked_paths(repo, ["a.md"]) == {"a.md"}


@pytest.mark.parametrize(
    "rule,present",
    [
        (".gitignore:1:data/", True),
        (".gitignore:9:data/", True),  # the line moved: the pattern is what counts
        (".gitignore:1:  data/", False),  # leading blanks are part of a pattern
        (".gitignore:1:other/", False),
        (".gitignore:3:*.log", True),
        (".git/info/exclude:1:secret/", True),
        ("sub/.gitignore:1:x", False),  # no such file
        ("no-colons", False),
        (".gitignore:one:data/", False),
    ],
)
def test_rule_in_place_looks_for_the_pattern_in_its_file(
    make_repo, rule: str, present: bool
) -> None:
    repo = make_repo({".gitignore": "# c\ndata/\n*.log \n", "main.py": M})
    (repo / ".git/info/exclude").write_text("secret/\n", encoding="utf-8", newline="")
    assert commit_mod.rule_in_place(repo, rule) is present


def test_rule_in_place_reads_an_absolute_source(make_repo, tmp_path) -> None:
    repo = make_repo({"main.py": M})
    exclude = tmp_path / "global-ignore"
    exclude.write_text("data/\n", encoding="utf-8", newline="")
    assert commit_mod.rule_in_place(repo, f"{exclude}:1:data/")
    assert not commit_mod.rule_in_place(repo, f"{exclude}:1:other/")


def test_rule_in_place_survives_a_file_that_is_not_text(make_repo) -> None:
    repo = make_repo({"main.py": M})
    (repo / ".gitignore").write_bytes(b"\xff\xfe data/\n")
    assert not commit_mod.rule_in_place(repo, ".gitignore:1:data/")
    (repo / ".gitignore").unlink()
    (repo / ".gitignore").mkdir()
    assert not commit_mod.rule_in_place(repo, ".gitignore:1:data/")


# --- fix round 1: Keep local when HEAD already tracks the app ------------------------------------
#
# open-brain's state. A previous run committed index.html, app.js, styles.css and vendor/*, and git
# skipped explorer/data/*. The recipe in SKILL.md Phase 4 step 7 must leave a clean tree, and the
# final backstop must pass, with the app files tracked and the data local.


def _run_build(capsys, repo: Path, template: Path) -> None:
    model = repo.parent / "model.json"
    model.write_text(
        (Path(__file__).parent / "fixtures" / "sample_model.json").read_text(encoding="utf-8"),
        encoding="utf-8",
        newline="",
    )
    code = main(
        [
            "build",
            "--model",
            str(model),
            "--explorer-dir",
            str(repo / "explorer"),
            "--template",
            str(template),
            "--run-dir",
            str(run_dir_of(repo)),
        ]
    )
    capsys.readouterr()
    assert code == 0


def _explorer_status(capsys, repo: Path) -> dict:
    code, out = run(capsys, "explorer-status", "--repo", str(repo))
    assert code == 0, out
    return out


def test_keep_local_with_a_committed_app_leaves_a_clean_tree_and_a_passing_backstop(
    make_repo, git, capsys, tmp_path
) -> None:
    from document_repo.build import TEMPLATE_DIR

    repo = make_repo({".gitignore": "data/\n", "main.py": M})
    base = head(git, repo)
    # The first run, with the old commit step: plain ``git add -- explorer``, which skipped data/.
    _run_build(capsys, repo, TEMPLATE_DIR)
    git(repo, "add", "--", "explorer")
    git(repo, "commit", "-q", "-m", "docs: add interactive project explorer")
    assert "explorer/data/state.json" not in git(repo, "ls-files")
    assert git(repo, "status", "--porcelain", "-uall") == ""

    # A later run on a newer template: the app files change, the data stays local.
    newer = tmp_path / "newer-template"
    shutil.copytree(TEMPLATE_DIR, newer)
    (newer / "app.js").write_text(
        (newer / "app.js").read_text(encoding="utf-8") + "\n// newer template\n",
        encoding="utf-8",
        newline="",
    )
    before = _explorer_status(capsys, repo)
    assert before["explorer"] == "ours" and before["kept_local"] is None
    assert before["incomplete"] == [
        "explorer/data/model.js",
        "explorer/data/model.json",
        "explorer/data/state.json",
    ]
    assert "explorer/app.js" in before["tracked"] and before["ignored_by"] == [".gitignore:1:data/"]
    _run_build(capsys, repo, newer)
    assert git(repo, "status", "--porcelain", "-uall").split("\n")[0] == " M explorer/app.js"

    # Step 7, kept local: commit what HEAD tracks (the command skips what did not change) ...
    code, out = commit(
        capsys, repo, *before["tracked"], ref=None, msg="docs: update the committed explorer app"
    )
    assert code == 0 and out["status"] == "ok" and out["paths"] == ["explorer/app.js"], out
    # ... then keep the rest local.
    code, out = run(capsys, "keep-local", "--repo", str(repo))
    assert code == 0 and out["rules"] == [".gitignore:1:data/"], out
    assert git(repo, "status", "--porcelain", "-uall") == ""
    code, out = run(capsys, "backstop", "--repo", str(repo), "--base", base)
    assert code == 0 and out["ok"] and out["status"] == [], out

    # The next run sees it: ours, kept local, and the same app files are still all that HEAD holds.
    after = _explorer_status(capsys, repo)
    assert after["explorer"] == "ours" and after["foreign_files"] == []
    assert after["kept_local"] == {"rules": [".gitignore:1:data/"], "gone": []}
    assert after["tracked"] == before["tracked"] and after["incomplete"] == before["incomplete"]
    # Rebuilding with an unchanged template changes nothing git sees, and committing is a skip.
    _run_build(capsys, repo, newer)
    assert git(repo, "status", "--porcelain", "-uall") == ""
    code, out = commit(capsys, repo, *after["tracked"], ref=None)
    assert code == 0 and out["status"] == "skip", out
    assert (repo / "explorer/data/state.json").is_file(), "the local explorer is still there"


def test_a_partial_build_in_a_kept_local_explorer_recovers_with_the_command_it_names(
    make_repo, git, capsys
) -> None:
    from document_repo.build import TEMPLATE_DIR

    repo = make_repo({".gitignore": "data/\n", "main.py": M})
    _run_build(capsys, repo, TEMPLATE_DIR)
    assert run(capsys, "keep-local", "--repo", str(repo))[0] == 0
    # write_explorer_data replaced model.json and stopped: the old state no longer matches.
    (repo / "explorer/data/model.json").write_text(
        '{"half": "written"}\n', encoding="utf-8", newline=""
    )
    model = repo.parent / "model.json"
    code = main(
        ["build", "--model", str(model), "--explorer-dir", str(repo / "explorer")]
        + ["--run-dir", str(run_dir_of(repo))]
    )
    err = capsys.readouterr().err
    assert code == 2 and "stopped partway" in err and "git clean -fdqx -- explorer" in err, err
    # The plain clean the committed-explorer message gives removes nothing here ...
    git(repo, "clean", "-fdq", "--", "explorer")
    assert (repo / "explorer/data/model.json").is_file()
    # ... the one this message gives does, and the next build is accepted.
    git(repo, "clean", "-fdqx", "--", "explorer")
    assert not (repo / "explorer").exists()
    _run_build(capsys, repo, TEMPLATE_DIR)
    assert _explorer_status(capsys, repo)["explorer"] == "ours"


# --- fix round 1: gaps the mutation run found, and the marker named in a refusal -----------------


def test_a_global_excludes_file_named_gitignore_is_not_taken_for_one_in_the_tree(
    make_repo, git, capsys, tmp_path
) -> None:
    # dirname("/home/me/.gitignore") is not a directory of the repository.
    exclude = tmp_path / "home" / ".gitignore"
    exclude.parent.mkdir()
    exclude.write_text("NOTES.md\n", encoding="utf-8", newline="")
    repo = make_repo({"main.py": M, "docs/guide.md": "# g\n"})
    git(repo, "config", "core.excludesFile", str(exclude))
    _put(repo, {"docs/guide.md": "# g2\n", "docs/NOTES.md": "# n\n"})
    code, out = commit(capsys, repo, "docs", ref=None)
    assert code == 2, out
    assert _suggestion(out["_err"]) == ("!docs/NOTES.md", str(exclude)), out["_err"]


def test_tracked_paths_does_not_list_what_a_directory_pathspec_holds(make_repo) -> None:
    repo = make_repo({"b/c.md": "c\n"})
    assert commit_mod.tracked_paths(repo, ["b"]) == set()


def test_the_refusal_says_to_delete_the_marker_when_the_marker_is_the_rule(
    make_repo, git, capsys
) -> None:
    from document_repo.build import TEMPLATE_DIR

    repo = make_repo({".gitignore": "data/\n", "main.py": M})
    _run_build(capsys, repo, TEMPLATE_DIR)
    git(repo, "add", "--", "explorer")  # HEAD holds the app, as after an old run
    git(repo, "commit", "-q", "-m", "explorer app")
    assert run(capsys, "keep-local", "--repo", str(repo))[0] == 0
    before = _snapshot(git, repo)
    code, out = commit(capsys, repo, "explorer", ref=None)
    err = out["_err"]
    assert code == 2 and "explorer/data/state.json (explorer/.gitignore:" in err, err
    assert "delete explorer/.gitignore" in err and "keep-local" in err, err
    assert "`!" not in err, "a negation in the marker would re-include one file, not the explorer"
    assert _snapshot(git, repo) == before
    # Deleting it, and adding the negation the owner wants, lets the explorer commit whole.
    (repo / "explorer/.gitignore").unlink()
    with open(repo / ".gitignore", "a", encoding="utf-8") as fh:
        fh.write("!explorer/data/\n")
    git(repo, "add", ".gitignore")
    git(repo, "commit", "-q", "-m", "publish the explorer data")
    code, out = commit(capsys, repo, "explorer", ref=None)
    assert code == 0 and "explorer/data/state.json" in out["paths"], out


# --- SE-H1: the backstop and the post-commit proof judge committed blobs ------------------------


@pytest.mark.parametrize("flag", ["--assume-unchanged", "--skip-worktree"])
def test_backstop_judges_the_commit_not_a_hidden_work_tree(
    make_repo, git, commit_files, capsys, flag
) -> None:
    # The review's PoC: HEAD commits a code change, the work tree holds a comment-only edit of
    # the base, and a flag makes git status report the tree clean. Judging the work tree passed.
    repo = make_repo({"m.py": "def f():\n    return 1\n"})
    base = head(git, repo)
    commit_files(repo, {"m.py": "def f():\n    return 2\n"}, "change")
    (repo / "m.py").write_text(
        "# a comment\ndef f():\n    return 1\n", encoding="utf-8", newline=""
    )
    git(repo, "update-index", flag, "m.py")
    assert git(repo, "status", "--porcelain") == ""
    code, out = run(capsys, "backstop", "--repo", str(repo), "--base", base)
    assert code == 1 and not out["ok"], out
    (bad,) = out["verify"]
    assert bad["path"] == "m.py" and not bad["ok"], bad
    assert flag.lstrip("-") in bad["detail"], bad


def test_backstop_fails_a_committed_code_change_even_with_a_matching_flag_cleared(
    make_repo, git, commit_files, capsys
) -> None:
    # Without any flag the committed blob is what is judged: a work tree that git sees as clean
    # and HEAD's code change fails on the code, not on the flag.
    repo = make_repo({"m.py": "def f():\n    return 1\n"})
    base = head(git, repo)
    commit_files(repo, {"m.py": "def f():\n    return 2\n"}, "change")
    code, out = run(capsys, "backstop", "--repo", str(repo), "--base", base)
    assert code == 1 and not out["ok"]
    assert out["verify"][0]["method"] == "python-ast", out


def test_backstop_passes_committed_comments_judged_from_blobs(
    make_repo, git, commit_files, capsys
) -> None:
    repo = make_repo({"m.py": M, "q.sql": "select 1;\n"})
    base = head(git, repo)
    commit_files(repo, {"m.py": M_COMMENTED, "q.sql": "-- One.\nselect 1;\n"}, "docs")
    code, out = run(capsys, "backstop", "--repo", str(repo), "--base", base)
    assert code == 0 and out["ok"], out
    assert [r["path"] for r in out["verify"]] == ["m.py", "q.sql"]


def test_backstop_fails_a_path_changed_only_in_the_work_tree(
    make_repo, git, capsys, monkeypatch
) -> None:
    # A path the work-tree listing reports but no commit since base touched has nothing
    # committed to judge, so it fails rather than being skipped (even if status were blind).
    repo = make_repo({"m.py": M})
    base = head(git, repo)
    (repo / "m.py").write_text(M_COMMENTED, encoding="utf-8", newline="")
    real_out = commit_mod._out
    monkeypatch.setattr(
        commit_mod, "_out", lambda top, *a: "" if a[0] == "status" else real_out(top, *a)
    )
    code, out = run(capsys, "backstop", "--repo", str(repo), "--base", base)
    assert code == 1 and not out["ok"], out
    assert "in the work tree but not in any commit" in out["verify"][0]["detail"], out


def test_post_commit_proof_judges_the_committed_blob(make_repo, git, capsys, monkeypatch) -> None:
    # A pre-commit hook stages a code change and puts the commented file back in the work tree.
    # The work-tree comparison is made to miss it (as a stat cache, fsmonitor or an
    # assume-unchanged flag can), so only a proof of the committed blob catches the change.
    repo = make_repo({"m.py": M})
    hook(
        repo,
        "pre-commit",
        GUARD
        + "printf 'x = 2\\n' > m.py && git add m.py\n"
        + "printf '# Why: x is the answer.\\nx = 1\\n' > m.py\n",
    )
    (repo / "m.py").write_text(M_COMMENTED, encoding="utf-8", newline="")
    real_changed = commit_mod._changed
    calls: list[int] = []

    def blind_after_the_first(*args: Any) -> list[str]:
        calls.append(1)
        return real_changed(*args) if len(calls) == 1 else []

    monkeypatch.setattr(commit_mod, "_changed", blind_after_the_first)
    pre = head(git, repo)
    code, out = commit(capsys, repo, "m.py")
    assert code == 1 and out["status"] == "undone", out
    assert "not comment-only" in out["detail"], out
    assert head(git, repo) == pre, "the code change must not stay on HEAD"


@pytest.mark.parametrize("flag", ["--assume-unchanged", "--skip-worktree"])
def test_post_commit_proof_refuses_a_flagged_path(
    make_repo, git, capsys, monkeypatch, flag
) -> None:
    # A path git is told not to look at cannot have its work tree trusted: refuse it.
    repo = make_repo({"m.py": M})
    (repo / "m.py").write_text(M_COMMENTED, encoding="utf-8", newline="")
    real_paths = commit_mod._paths

    def flag_on_diff_tree(top: Path, *args: str) -> list[str]:
        if args and args[0] == "diff-tree":
            git(repo, "update-index", flag, "m.py")
        return real_paths(top, *args)

    monkeypatch.setattr(commit_mod, "_paths", flag_on_diff_tree)
    code, out = commit(capsys, repo, "m.py")
    # skip-worktree also makes the undo's checkout refuse the path, which is a "stop".
    assert code == 1 and out["status"] in ("undone", "stop"), out
    assert flag.lstrip("-") in json.dumps(out["verify"]), out
    assert "not comment-only" in out["detail"], out


def test_backstop_fails_a_passing_commit_whose_work_tree_differs_unseen(
    make_repo, git, commit_files, capsys, monkeypatch
) -> None:
    # The commit is comment-only, but the work tree holds other bytes and git status is blind
    # (a stale stat cache or fsmonitor): the "tree equals HEAD" claim is false, so it fails.
    repo = make_repo({"m.py": M})
    base = head(git, repo)
    commit_files(repo, {"m.py": M_COMMENTED}, "docs")
    (repo / "m.py").write_text(M_CHANGED, encoding="utf-8", newline="")
    real_out = commit_mod._out
    monkeypatch.setattr(
        commit_mod, "_out", lambda top, *a: "" if a[0] == "status" else real_out(top, *a)
    )
    code, out = run(capsys, "backstop", "--repo", str(repo), "--base", base)
    assert code == 1 and not out["ok"], out
    (bad,) = out["verify"]
    assert bad["method"] == "python-ast" and "differs from HEAD" in bad["detail"], bad


# --- review fix 1/6/7: attributes outside the commit ----------------------------------------------

SH = 'echo hi\nrm -rf "$X"\n'
SH_COMMENTED = "# remove the scratch dir\n" + SH


def _exclude(repo: Path, line: str) -> None:
    with open(repo / ".git" / "info" / "exclude", "a") as fh:
        fh.write(line + "\n")


def _recheckout(git: Callable[..., str], repo: Path, rel: str) -> None:
    (repo / rel).unlink()
    git(repo, "checkout", "--", rel)


def test_backstop_fails_a_crlf_commit_hidden_by_untracked_eol_crlf(
    make_repo, git, commit_files, capsys
) -> None:
    # Reviewer PoC b3: the commit turns an LF script into CRLF and adds a comment. An untracked,
    # excluded `* text eol=crlf` made both sides read as CRLF, so the change passed.
    repo = make_repo({"m.sh": SH})
    base = head(git, repo)
    commit_files(repo, {"m.sh": SH_COMMENTED.replace("\n", "\r\n").encode()}, "change")
    (repo / ".gitattributes").write_text("* text eol=crlf\n", encoding="utf-8", newline="")
    _exclude(repo, ".gitattributes")
    _recheckout(git, repo, "m.sh")
    code, out = run(capsys, "backstop", "--repo", str(repo), "--base", base)
    assert code == 1 and not out["ok"], out
    details = " ".join(r["detail"] for r in out["verify"])
    assert "attributes outside any commit" in details, out
    # With the attribute file gone, the stored blobs still show the line-ending change.
    (repo / ".gitattributes").unlink()
    _recheckout(git, repo, "m.sh")
    assert git(repo, "status", "--porcelain") == ""
    code, out = run(capsys, "backstop", "--repo", str(repo), "--base", base)
    assert code == 1 and "line endings" in out["verify"][0]["detail"], out


def test_backstop_fails_under_info_attributes(make_repo, git, commit_files, capsys) -> None:
    # Reviewer PoC b2: the same change, hidden by .git/info/attributes.
    repo = make_repo({"m.sh": SH})
    base = head(git, repo)
    commit_files(repo, {"m.sh": SH_COMMENTED.replace("\n", "\r\n").encode()}, "change")
    (repo / ".git" / "info" / "attributes").write_text(
        "* text=auto eol=crlf\n", encoding="utf-8", newline=""
    )
    _recheckout(git, repo, "m.sh")
    code, out = run(capsys, "backstop", "--repo", str(repo), "--base", base)
    assert code == 1 and not out["ok"], out
    details = [r["detail"].replace(os.sep, "/") for r in out["verify"]]
    assert any("info/attributes sets rules" in d for d in details), out


def test_backstop_fails_a_last_line_crlf_change(make_repo, git, commit_files, capsys) -> None:
    # Reviewer PoC b1: only the last line gains a CR, under an untracked text=auto eol=crlf.
    repo = make_repo({"m.sh": SH})
    base = head(git, repo)
    commit_files(repo, {"m.sh": SH_COMMENTED[:-1].encode() + b"\r\n"}, "change")
    (repo / ".gitattributes").write_text("* text=auto eol=crlf\n", encoding="utf-8", newline="")
    _exclude(repo, ".gitattributes")
    code, out = run(capsys, "backstop", "--repo", str(repo), "--base", base)
    assert code == 1 and not out["ok"], out


@pytest.mark.parametrize("flag", ["--assume-unchanged", "--skip-worktree"])
def test_backstop_refuses_a_flagged_gitattributes_over_a_judged_path(
    make_repo, git, commit_files, capsys, flag
) -> None:
    # Review fix 6: a .gitattributes the branch never touched still counts when git reads it
    # for a judged path (here other/m.py).
    repo = make_repo({"other/m.py": M, "other/.gitattributes": "# none\n"})
    base = head(git, repo)
    commit_files(repo, {"other/m.py": M_COMMENTED}, "docs")
    git(repo, "update-index", flag, "other/.gitattributes")
    code, out = run(capsys, "backstop", "--repo", str(repo), "--base", base)
    assert code == 1 and not out["ok"], out
    bad = [r for r in out["verify"] if not r["ok"]]
    assert any("other/.gitattributes is flagged" in r["detail"] for r in bad), out


def test_backstop_refuses_an_untracked_ignored_gitattributes_over_a_judged_path(
    make_repo, git, commit_files, capsys
) -> None:
    repo = make_repo({"vendor/m.py": M})
    base = head(git, repo)
    commit_files(repo, {"vendor/m.py": M_COMMENTED}, "docs")
    (repo / "vendor" / ".gitattributes").write_text(
        "* text eol=crlf\n", encoding="utf-8", newline=""
    )
    _exclude(repo, "vendor/.gitattributes")
    code, out = run(capsys, "backstop", "--repo", str(repo), "--base", base)
    assert code == 1 and "vendor/.gitattributes is not tracked" in json.dumps(out), out


def test_backstop_allows_a_sparse_flag_on_an_unrelated_file(
    make_repo, git, commit_files, capsys
) -> None:
    # A sparse checkout's skip-worktree on a file the branch did not touch is not refused.
    repo = make_repo({"m.py": M, "far/data.bin": "x\n"})
    base = head(git, repo)
    commit_files(repo, {"m.py": M_COMMENTED}, "docs")
    git(repo, "update-index", "--skip-worktree", "far/data.bin")
    code, out = run(capsys, "backstop", "--repo", str(repo), "--base", base)
    assert code == 0 and out["ok"], out


def test_precheck_refuses_attributes_outside_the_commit(make_repo, git, capsys) -> None:
    # Review fix 7: the pre-commit precheck refuses what the post-commit proof would.
    repo = make_repo({"other/m.py": M, "other/.gitattributes": "# none\n"})
    git(repo, "update-index", "--assume-unchanged", "other/.gitattributes")
    (repo / "other" / "m.py").write_text(M_COMMENTED, encoding="utf-8", newline="")
    pre = head(git, repo)
    code, out = commit(capsys, repo, "other/m.py")
    assert code == 1 and out["status"] == "precheck", out
    assert "other/.gitattributes is flagged" in json.dumps(out["verify"]), out
    assert head(git, repo) == pre


# --- timeouts: the runner bounds every git this module starts --------------------------------


def test_a_pre_commit_hook_that_outlives_the_commit_timeout_is_stop_with_the_undo(
    make_repo, git, capsys, monkeypatch
) -> None:
    repo = make_repo({"m.py": M})
    pre = head(git, repo)
    (repo / "m.py").write_text(M_COMMENTED, encoding="utf-8", newline="")
    hook(repo, "pre-commit", "sleep 5\n")
    monkeypatch.setattr(gitrun, "COMMIT_TIMEOUT", 1)
    code, out = commit(capsys, repo, "m.py")
    assert code == 1 and out["status"] == "stop", out
    assert "GitTimeout" in out["detail"] and "timed out after 1s" in out["detail"], out
    assert "nothing was committed and the index is empty" in out["detail"], out
    assert head(git, repo) == pre
    assert staged(git, repo) == ""
    assert (repo / "m.py").read_text(
        encoding="utf-8"
    ) == M_COMMENTED  # the edit is still in the work tree
    assert not (repo / ".git" / "index.lock").exists()


def test_the_commit_timeout_is_read_when_commit_runs(make_repo, git, capsys, monkeypatch) -> None:
    repo = make_repo({"m.py": M})
    (repo / "m.py").write_text(M_COMMENTED, encoding="utf-8", newline="")
    seen: list[float | None] = []
    real = gitrun.run_git

    def spy(top: Any, *args: str, **kw: Any) -> Any:
        if args[0] == "commit":
            seen.append(kw.get("timeout"))
        return real(top, *args, **kw)

    monkeypatch.setattr(commit_mod, "run_git", spy)
    monkeypatch.setattr(gitrun, "COMMIT_TIMEOUT", 123)
    code, out = commit(capsys, repo, "m.py")
    assert code == 0 and seen == [123], (out, seen)


def _slow_git(monkeypatch: pytest.MonkeyPatch, seconds: int = 30) -> None:
    """Every git the runner starts becomes a process that sleeps; READ_TIMEOUT is 1 s."""
    monkeypatch.setattr(gitrun, "READ_TIMEOUT", 1)
    real = gitrun._popen

    def popen(argv: list[str], **kwargs: Any) -> Any:
        return real([sys.executable, "-c", f"import time; time.sleep({seconds})"], **kwargs)

    monkeypatch.setattr(gitrun, "_popen", popen)


def test_a_timeout_in_the_commit_helpers_is_a_git_error(tmp_path, monkeypatch) -> None:
    _slow_git(monkeypatch)
    for call in (
        lambda: commit_mod._run(tmp_path, "status"),
        lambda: commit_mod._out(tmp_path, "status"),
        lambda: commit_mod._differs(tmp_path, "HEAD", ["m.py"]),
        lambda: commit_mod.ignore_rules(tmp_path, ["a.md"]),
        lambda: list(commit_mod._stream(tmp_path, "ls-files")),
    ):
        with pytest.raises(commit_mod.GitError, match="timed out"):
            call()


def test_a_timeout_in_changes_and_manifest_is_a_git_error(tmp_path, monkeypatch) -> None:
    _slow_git(monkeypatch)
    for call in (
        lambda: changes_mod._git(tmp_path, "status"),
        lambda: changes_mod._git_out(tmp_path, "rev-parse", "HEAD"),
        lambda: manifest_mod._git(tmp_path, "cat-file", "-e", "x"),
        lambda: manifest_mod.resolve_commit(tmp_path, "HEAD"),
    ):
        with pytest.raises(gitrun.GitTimeout):
            call()


# --- 6.2: one attribute check per step ------------------------------------------------------------


def test_a_hook_that_writes_info_attributes_fails_the_post_commit_proof(
    make_repo, git, capsys
) -> None:
    # The precheck passed before the hook ran; the check after the commit sees what it wrote.
    repo = make_repo({"m.py": M})
    pre = head(git, repo)
    (repo / "m.py").write_text(M_COMMENTED, encoding="utf-8", newline="")
    # A rule that changes no byte here, so only the attribute check can catch it.
    hook(repo, "pre-commit", "printf '*.md text\\n' > .git/info/attributes\n")
    code, out = commit(capsys, repo, "m.py")
    assert code == 1 and out["status"] == "undone", out
    assert "attributes outside any commit apply to the committed files" in out["detail"], out
    assert any(
        r["path"] == "m.py" and "info/attributes sets rules" in r["detail"].replace(os.sep, "/")
        for r in out["verify"]
    ), out
    assert head(git, repo) == pre


def test_precheck_fails_every_changed_file_on_one_attribute_problem(make_repo, git, capsys) -> None:
    # A modified .gitattributes over one path fails the whole batch, not only that path (D74).
    repo = make_repo({"a/m.py": M, "b/n.py": M, "a/.gitattributes": "# none\n"})
    (repo / "a" / ".gitattributes").write_text("* text eol=crlf\n", encoding="utf-8", newline="")
    (repo / "a" / "m.py").write_text(M_COMMENTED, encoding="utf-8", newline="")
    (repo / "b" / "n.py").write_text(M_COMMENTED, encoding="utf-8", newline="")
    code, out = commit(capsys, repo, "a/m.py", "b/n.py")
    assert code == 1 and out["status"] == "precheck", out
    failed = {r["path"]: r["detail"] for r in out["verify"]}
    assert set(failed) == {".gitattributes", "a/m.py", "b/n.py"}, out
    assert all("a/.gitattributes differs from HEAD" in d for d in failed.values()), out


def test_precheck_runs_the_attribute_check_once_and_hands_it_on(
    make_repo, git, capsys, monkeypatch
) -> None:
    import document_repo.verify as verify_mod

    repo = make_repo({"a/m.py": M, "b/n.py": M})
    (repo / "a" / "m.py").write_text(M_COMMENTED, encoding="utf-8", newline="")
    (repo / "b" / "n.py").write_text(M_COMMENTED, encoding="utf-8", newline="")
    calls: list[object] = []
    real = verify_mod.attribute_source_problem

    def counted(top: Path, rel: object = None) -> str | None:
        calls.append(rel)
        return real(top, rel)  # type: ignore[arg-type]

    monkeypatch.setattr(verify_mod, "attribute_source_problem", counted)
    monkeypatch.setattr(commit_mod, "attribute_source_problem", counted)
    code, out = commit(capsys, repo, "a/m.py", "b/n.py")
    assert code == 0 and out["status"] == "ok", out
    # One batched check before the commit and one after it; no per-file checks.
    assert calls == [["a/m.py", "b/n.py"], ["a/m.py", "b/n.py"]], calls


def test_backstop_fails_every_file_when_the_check_after_the_proofs_fails(
    make_repo, git, commit_files, capsys, monkeypatch
) -> None:
    # The two checks bracket the proofs: attributes that appear while they run fail them all.
    repo = make_repo({"a/m.py": M, "b/n.py": M})
    base = head(git, repo)
    commit_files(repo, {"a/m.py": M_COMMENTED, "b/n.py": M_COMMENTED}, "docs")
    answers = iter([None, "attributes outside any commit: late"])
    monkeypatch.setattr(commit_mod, "attribute_source_problem", lambda top, rel: next(answers))
    code, out = run(capsys, "backstop", "--repo", str(repo), "--base", base)
    assert code == 1 and not out["ok"], out
    assert [(r["path"], r["ok"]) for r in out["verify"]] == [
        ("a/m.py", False),
        ("b/n.py", False),
        (".gitattributes", False),
    ], out
    assert all(r["detail"] == "attributes outside any commit: late" for r in out["verify"]), out


def test_backstop_fails_every_file_when_the_first_check_fails(
    make_repo, git, commit_files, capsys, monkeypatch
) -> None:
    import document_repo.verify as verify_mod

    repo = make_repo({"a/m.py": M, "b/n.py": M, "a/.gitattributes": "# none\n"})
    base = head(git, repo)
    commit_files(repo, {"a/m.py": M_COMMENTED, "b/n.py": M_COMMENTED}, "docs")
    real = verify_mod._git_plain

    def broken(top: Path, *args: str) -> subprocess.CompletedProcess[bytes]:
        if "diff" in args and "--name-only" in args and "--literal-pathspecs" in args:
            return subprocess.CompletedProcess(args, 128, b"", b"fatal: boom")
        return real(top, *args)

    monkeypatch.setattr(verify_mod, "_git_plain", broken)
    code, out = run(capsys, "backstop", "--repo", str(repo), "--base", base)
    assert code == 1 and not out["ok"], out
    bad = {r["path"] for r in out["verify"] if "git diff failed" in r["detail"]}
    assert bad == {"a/m.py", "b/n.py", ".gitattributes"}, out


# --- plan v15 item 6.3: the backstop reads in batches --------------------------------------------

#: Names that a line-based protocol could misread: a space, a quote, a backslash, a leading quote,
#: a newline and a trailing carriage return. Not valid file names on Windows.
ODD_NAMES = ["sp ace.up", 'quo"te.up', "back\\slash.up", '"lead.up', "new\nline.up", "cr\r.up"]


@pytest.mark.skipif(sys.platform == "win32", reason="the odd names are not Windows file names")
def test_hash_object_stdin_paths_applies_the_filters_of_each_path_u2(make_repo, git) -> None:
    """U2: ``hash-object --stdin-paths`` hashes each file through its own path's filters, exactly
    as ``hash-object --path=<path>`` does, so the backstop may batch the work-tree hash."""
    files: dict[str, str | bytes] = {
        ".gitattributes": "*.txt text eol=crlf\n*.up filter=up\n",
        "a.txt": b"a\r\nb\r\n",
        "x.up": "hello\n",
        "plain.py": M,
        "sub/.gitattributes": "*.dat filter=up\n",
        "sub/q.dat": "lower\n",
        "sub/q.txt": "lower\n",
        **{name: f"{name}\n" for name in ODD_NAMES},
    }
    repo = make_repo({"seed.py": M})
    git(repo, "config", "filter.up.clean", "tr a-z A-Z")
    git(repo, "config", "filter.up.smudge", "cat")
    for rel, content in files.items():
        (repo / rel).parent.mkdir(parents=True, exist_ok=True)
        (repo / rel).write_bytes(content if isinstance(content, bytes) else content.encode())
    paths = sorted(p for p in files if not p.endswith(".gitattributes"))
    one_by_one = [
        git(repo, "hash-object", f"--path={p}", "--", str(repo / p)).strip() for p in paths
    ]
    unfiltered = [git(repo, "hash-object", "--no-filters", "--", p).strip() for p in paths]
    assert changes_mod.work_tree_blob_ids(repo, paths) == one_by_one
    # Not vacuous: the filters changed most of these hashes, and left plain.py alone.
    changed = {p for p, a, b in zip(paths, one_by_one, unfiltered, strict=True) if a != b}
    assert changed == set(paths) - {"plain.py", "sub/q.txt"}, changed


def test_work_tree_blob_ids_fails_the_batch(make_repo, monkeypatch) -> None:
    repo = make_repo({"m.py": M, "n.py": N})
    assert changes_mod.work_tree_blob_ids(repo, []) == []
    with pytest.raises(ValueError, match="hash-object failed"):
        changes_mod.work_tree_blob_ids(repo, ["m.py", "gone.py", "n.py"])
    real = changes_mod.run_git

    def short(top: Path, *args: str, **kwargs: Any) -> subprocess.CompletedProcess[bytes]:
        proc = real(top, *args, **kwargs)
        return subprocess.CompletedProcess(proc.args, 0, proc.stdout.split(b"\n")[0] + b"\n", b"")

    monkeypatch.setattr(changes_mod, "run_git", short)
    with pytest.raises(ValueError, match="printed 1 ids for 2 files"):
        changes_mod.work_tree_blob_ids(repo, ["m.py", "n.py"])


def test_index_tags_reads_what_the_one_path_check_reads(make_repo, git, monkeypatch) -> None:
    repo = make_repo({"m.py": M, "flag.py": M, "d/x.py": M, "d/y.py": M, "e-f.py": M})
    git(repo, "update-index", "--assume-unchanged", "flag.py")
    git(repo, "update-index", "--skip-worktree", "d/x.py")
    paths = ["m.py", "flag.py", "d", "e", "gone.py", "d/y.py"]
    monkeypatch.setattr(verify_mod_(), "_PATHSPEC_CHUNK", 6)  # several ls-files calls
    tags = changes_mod.index_tags(repo, paths)
    # "d" is a directory in the index: its first entry's tag, as a literal pathspec reads it.
    assert tags == {"m.py": "H", "flag.py": "h", "d": "S", "d/y.py": "H"}, tags
    for path in paths:
        try:
            changes_mod.require_plain_index_entry(repo, path)
            one = None
        except ValueError as exc:
            one = str(exc)
        assert changes_mod.index_entry_problem(path, tags.get(path, "")) == one, path


def verify_mod_() -> Any:
    import document_repo.verify as verify_mod

    return verify_mod


def _mixed_branch(
    make_repo: Callable[..., Path], git: Callable[..., str]
) -> tuple[Path, str, str, list[str]]:
    """A branch whose commit holds every kind of proof result, and the paths it changed."""
    base_files: dict[str, str | bytes] = {
        "ok.py": M,
        "deep/a/b/ok2.py": M,
        "we ird.py": M,
        "code.py": M,
        "mode.sh": SH,
        "crlf.sh": SH,
        "bin.py": M,
        "gone.py": M,
        "data.xyz": "x\n",
        "db/migrations/001.sql": "select 1;\n",
        "hidden.py": M,
        "stale.py": M,
        "missing.py": M,
        "asdir.py": M,
    }
    if sys.platform != "win32":
        base_files["link.py"] = M
    repo = make_repo(base_files)
    base = head(git, repo)
    for rel in ("ok.py", "deep/a/b/ok2.py", "we ird.py", "hidden.py", "stale.py", "missing.py"):
        (repo / rel).write_text(M_COMMENTED, encoding="utf-8", newline="")
    (repo / "asdir.py").write_text(M_COMMENTED, encoding="utf-8", newline="")
    (repo / "code.py").write_text(M_CHANGED, encoding="utf-8", newline="")
    (repo / "mode.sh").write_text(SH_COMMENTED, encoding="utf-8", newline="")
    (repo / "crlf.sh").write_bytes(SH_COMMENTED.replace("\n", "\r\n").encode())
    (repo / "bin.py").write_bytes(b"x = 1  # \xff\n")
    (repo / "gone.py").unlink()
    (repo / "new.py").write_text(M_COMMENTED, encoding="utf-8", newline="")
    (repo / "data.xyz").write_text("# x\nx\n", encoding="utf-8", newline="")
    (repo / "db/migrations/001.sql").write_text("-- one\nselect 1;\n", encoding="utf-8", newline="")
    if sys.platform != "win32":
        (repo / "link.py").unlink()
        (repo / "link.py").symlink_to("ok.py")
    git(repo, "add", "-A")
    git(repo, "update-index", "--chmod=+x", "mode.sh")
    git(repo, "commit", "-q", "-m", "docs")
    tip = head(git, repo)
    # After the commit: a flag that hides a code change, a work tree that differs, one gone, and
    # one that is now a directory.
    (repo / "hidden.py").write_text(M_CHANGED, encoding="utf-8", newline="")
    git(repo, "update-index", "--assume-unchanged", "hidden.py")
    (repo / "stale.py").write_text(M_CHANGED, encoding="utf-8", newline="")
    (repo / "missing.py").unlink()
    (repo / "asdir.py").unlink()
    (repo / "asdir.py").mkdir()
    (repo / "asdir.py" / "x").write_text("x\n", encoding="utf-8", newline="")
    rels = sorted(p for p in git(repo, "diff", "--name-only", "-z", base, tip).split("\0") if p)
    return repo, base, tip, rels


@pytest.mark.parametrize("round_size", [128, 3])
def test_batched_proofs_equal_the_per_file_proofs(make_repo, git, monkeypatch, round_size) -> None:
    """Every per-file verdict and detail is unchanged by the batching (item 6.3)."""
    repo, base, tip, rels = _mixed_branch(make_repo, git)
    checked = frozenset(rels)
    one_by_one = {rel: commit_mod.committed_proof(repo, base, tip, rel, checked) for rel in rels}
    monkeypatch.setattr(commit_mod, "_PROOF_ROUND", round_size)
    seen: list[list[str]] = []
    real = gitrun._popen

    def popen(argv: list[str], **kwargs: object) -> object:
        seen.append(argv)
        return real(argv, **kwargs)

    monkeypatch.setattr(gitrun, "_popen", popen)
    batched = commit_mod._committed_proofs(repo, base, tip, rels, checked)
    assert batched == one_by_one
    passed = {rel for rel, r in batched.items() if r["ok"]}
    assert passed == {"ok.py", "deep/a/b/ok2.py", "we ird.py"}, batched
    details = {r["detail"].split(":")[0] for r in batched.values() if not r["ok"]}
    assert len(details) >= 8, details  # not vacuous: many kinds of failure, each as before
    # The git processes come per round, not per file.
    rounds = -(-len(rels) // round_size)
    assert sum("--batch" in a for a in seen) == rounds, seen
    assert sum("--stdin-paths" in a for a in seen) <= rounds, seen
    assert sum("ls-tree" in a for a in seen) == 2, seen
    # The one-file fallback runs only where a passing blob proof meets a work-tree path that is
    # not a readable file (missing.py is gone, asdir.py is a directory).
    single = [a[-1] for a in seen if "hash-object" in a and "--stdin-paths" not in a]
    assert sorted(Path(p).name for p in single) == ["asdir.py", "missing.py"], single


def test_backstop_fails_only_the_files_whose_proof_fails(
    make_repo, git, commit_files, capsys
) -> None:
    repo = make_repo({"m.py": M, "mode.sh": SH, "code.py": M})
    base = head(git, repo)
    (repo / "m.py").write_text(M_COMMENTED, encoding="utf-8", newline="")
    (repo / "mode.sh").write_text(SH_COMMENTED, encoding="utf-8", newline="")
    (repo / "code.py").write_text(M_CHANGED, encoding="utf-8", newline="")
    git(repo, "add", "-A")
    git(repo, "update-index", "--chmod=+x", "mode.sh")
    git(repo, "commit", "-q", "-m", "docs")
    code, out = run(capsys, "backstop", "--repo", str(repo), "--base", base)
    assert code == 1 and not out["ok"], out
    verdicts = {r["path"]: r["ok"] for r in out["verify"]}
    assert verdicts == {"code.py": False, "m.py": True, "mode.sh": False}, out
    assert "file mode changed: 100644 -> 100755" in json.dumps(out["verify"]), out


#: A git that fails, by a token only the batched call it stands for carries.
BATCHED_CALLS = {
    "ls-files -v": lambda argv: "-v" in argv and "--literal-pathspecs" not in argv,
    "ls-tree -r": lambda argv: "ls-tree" in argv and "-r" in argv,
    "cat-file --batch": lambda argv: "--batch" in argv,
    "hash-object --stdin-paths": lambda argv: "--stdin-paths" in argv,
}


@pytest.mark.parametrize("call", list(BATCHED_CALLS))
def test_backstop_fails_every_file_when_a_batched_call_fails_d74(
    make_repo, git, commit_files, capsys, monkeypatch, call
) -> None:
    repo = make_repo({"a/m.py": M, "b/n.py": N})
    base = head(git, repo)
    commit_files(repo, {"a/m.py": M_COMMENTED, "b/n.py": N_COMMENTED}, "docs")
    real = gitrun._popen
    hits: list[list[str]] = []

    def popen(argv: list[str], **kwargs: object) -> object:
        if BATCHED_CALLS[call](argv):
            hits.append(argv)
            argv = [sys.executable, "-c", "import sys; sys.stderr.write('fatal: boom'); exit(128)"]
        return real(argv, **kwargs)

    monkeypatch.setattr(gitrun, "_popen", popen)
    code, out = run(capsys, "backstop", "--repo", str(repo), "--base", base)
    assert hits, f"{call} never ran"
    assert code == 1 and not out["ok"], out
    assert [r["path"] for r in out["verify"]] == ["a/m.py", "b/n.py"], out
    assert all(not r["ok"] and "boom" in r["detail"] for r in out["verify"]), out


@pytest.mark.parametrize("token", ["ls-tree", "--batch", "--stdin-paths"])
def test_backstop_timeout_in_a_batched_call_returns_no_result_d74(
    make_repo, git, commit_files, capsys, hang_git, token
) -> None:
    repo = make_repo({"m.py": M})
    base = head(git, repo)
    commit_files(repo, {"m.py": M_COMMENTED}, "docs")
    seen = hang_git(token)
    code, out = run(capsys, "backstop", "--repo", str(repo), "--base", base)
    assert any(token in argv for argv in seen), seen
    assert code == 2 and "timed out" in out["_err"] and "verify" not in out, out


def test_read_blobs_maps_each_answer(make_repo, git) -> None:
    import document_repo.verify as verify_mod

    repo = make_repo({"m.py": M, "bad.py": b"\xff\n"})
    text = git(repo, "rev-parse", "HEAD:m.py").strip()
    binary = git(repo, "rev-parse", "HEAD:bad.py").strip()
    tree = git(repo, "rev-parse", "HEAD^{tree}").strip()
    absent = "0" * 39 + "1"
    assert verify_mod.read_blobs(repo, []) == {}
    got = verify_mod.read_blobs(repo, [text, binary, tree, absent, text])
    assert got == {text: M, binary: None, tree: None, absent: None}


@pytest.mark.parametrize(
    "stdout",
    [
        b"",
        b"other blob 2\nx\n",
        b"{oid} blob\n",
        b"{oid} blob 9\nx\n",
        b"{oid} blob 1\nxy",
        b"{oid} blob 1\nx\nextra",
    ],
)
def test_read_blobs_refuses_output_it_does_not_understand(make_repo, monkeypatch, stdout) -> None:
    import document_repo.verify as verify_mod

    repo = make_repo({"m.py": M})
    oid = "1" * 40
    canned = subprocess.CompletedProcess([], 0, stdout.replace(b"{oid}", oid.encode()), b"")
    monkeypatch.setattr(verify_mod, "run_git", lambda *a, **k: canned)
    with pytest.raises(commit_mod.GitError, match="cat-file"):
        verify_mod.read_blobs(repo, [oid])
    failed = subprocess.CompletedProcess([], 128, b"", b"fatal: boom")
    monkeypatch.setattr(verify_mod, "run_git", lambda *a, **k: failed)
    with pytest.raises(commit_mod.GitError, match="boom"):
        verify_mod.read_blobs(repo, [oid])


def test_tree_blobs_keeps_the_wanted_blobs_only(make_repo, git) -> None:
    import document_repo.verify as verify_mod

    repo = make_repo({"m.py": M, "d/n.py": N, "other.py": M})
    tip = head(git, repo)
    got = verify_mod.tree_blobs(repo, tip, {"m.py", "d/n.py", "d", "gone.py"})
    assert got == {
        "m.py": ("100644", git(repo, "rev-parse", "HEAD:m.py").strip(), len(M.encode())),
        "d/n.py": ("100644", git(repo, "rev-parse", "HEAD:d/n.py").strip(), len(N.encode())),
    }
    with pytest.raises(commit_mod.GitError, match="ls-tree failed"):
        verify_mod.tree_blobs(repo, "0" * 40, {"m.py"})


@pytest.mark.parametrize("raw", [b"100644 blob abc\0", b"100644 blob abc\tm.py"])
def test_tree_blobs_refuses_output_it_does_not_understand(make_repo, monkeypatch, raw) -> None:
    import io
    from contextlib import contextmanager

    import document_repo.verify as verify_mod

    repo = make_repo({"m.py": M})

    @contextmanager
    def canned(*args: Any, **kwargs: Any) -> Any:
        yield gitrun.GitStream(args=[], stdout=io.BytesIO(raw), returncode=0)

    monkeypatch.setattr(verify_mod, "stream_git", canned)
    with pytest.raises(commit_mod.GitError, match="unexpected git ls-tree output"):
        verify_mod.tree_blobs(repo, "HEAD", {"m.py"})
