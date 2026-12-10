"""The skill text and the tool must describe the same output: checked here, from both sides.

SKILL.md and its references restate the JSON key set of each subcommand the skill reads, and the
skill stops on any key the text does not name (H-SKEW). These tests parse each restated set out
of the Markdown and compare it with what the tool actually prints. Nothing here copies a key
list: the expected side comes from the docs, the actual side from running the tool, so the two
cannot drift apart with the suite green. The contract number SKILL.md states is checked against
``CONTRACT_VERSION`` the same way, and so is every stderr fragment the update-mode table tells the
skill to match.
"""

from __future__ import annotations

import json
import os
import re
from collections.abc import Callable
from pathlib import Path
from typing import Any

import pytest

from conftest import WRITERS, locked, run_dir_of, with_run_dir
from document_repo import CONTRACT_VERSION, build
from document_repo.cli import main

SKILL_DIR = Path(__file__).resolve().parents[3] / "skills" / "document-repo"
SRC_DIR = Path(__file__).resolve().parents[1] / "src" / "document_repo"
FIXTURE = Path(__file__).parent / "fixtures" / "sample_model.json"

#: A backticked key set: ``{"a", "b"}``, ``{"warnings": [...]}``, or a list of one ``[{...}]``.
_KEY_SET = re.compile(r"`\[?(\{[^`]*\})\]?`")
_KEY = re.compile(r'"([a-z_]+)"')


def _doc(name: str) -> str:
    return (SKILL_DIR / name).read_text(encoding="utf-8")


def documented(name: str, anchor: str) -> set[str]:
    """The first backticked key set at or after ``anchor`` in ``name`` (a path under the skill).

    The anchor says where a subcommand's output is described; the keys come from the text.
    """
    text = _doc(name)
    start = text.index(anchor)
    found = _KEY_SET.search(text, start)
    assert found is not None, f"no key set after {anchor!r} in {name}"
    keys = set(_KEY.findall(found.group(1)))
    assert keys, f"empty key set after {anchor!r} in {name}: {found.group(0)}"
    return keys


def documented_table(name: str, header: str) -> list[list[str]]:
    """The rows of the Markdown table whose header row starts with ``header``, as cell lists."""
    lines = _doc(name).splitlines()
    first = next(i for i, line in enumerate(lines) if line.strip().startswith(header))
    rows = []
    for line in lines[first + 2 :]:
        if not line.strip().startswith("|"):
            break
        rows.append([cell.strip() for cell in line.strip().strip("|").split("|")])
    return rows


def _ticked(cell: str) -> list[str]:
    return re.findall(r"`([^`]+)`", cell)


@pytest.fixture
def make_repo(
    make_repo: Callable[[dict[str, str | bytes]], Path],
) -> Callable[[dict[str, str | bytes]], Path]:
    """Every repository here is one a run has begun on, so the writers accept it (D79)."""
    return locked(make_repo)


def _run(capsys, argv: list[str], codes: tuple[int, ...] = (0,)) -> Any:
    # A writer gets the --run-dir of the run begin started on its --repo.
    code = main(with_run_dir(argv))
    out = capsys.readouterr()
    assert code in codes, (argv, code, out.err)
    return json.loads(out.out)


# --- the contract number ------------------------------------------------------------------------


def test_skill_states_the_tools_contract_version() -> None:
    text = _doc("SKILL.md")
    stated = re.findall(r"\*\*tool contract (\d+)\*\*", text)
    assert stated == [str(CONTRACT_VERSION)], stated
    checks = re.findall(r"--expect-contract (\d+)", text)
    assert checks and set(checks) == {str(CONTRACT_VERSION)}, checks
    assert re.search(rf"contract is not {CONTRACT_VERSION}\b", text)


def test_skill_never_searches_the_home_directory_for_the_tool() -> None:
    text = _doc("SKILL.md")
    assert "find ~" not in text and "find $HOME" not in text


# --- key sets: each subcommand's output against the text that restates it -----------------------


@pytest.fixture
def documented_repo(make_repo, git, commit_files, tmp_path, capsys):
    """A repo with a build committed and a Traps: comment, so every subcommand has output."""
    repo = make_repo(
        {
            "src/api/routes.py": "import x\n" + "\n" * 10 + "async def create_note(b):\n"
            "    return b\n    # x\n",
            "db/store.py": "x = 1\n",
        }
    )
    base = git(repo, "rev-parse", "HEAD").strip()
    model = json.loads(FIXTURE.read_text(encoding="utf-8"))
    model["meta"]["source_commit"] = base
    model_file = tmp_path / "model.json"
    model_file.write_text(json.dumps(model), encoding="utf-8", newline="")
    argv = ["build", "--model", str(model_file), "--explorer-dir", str(repo / "explorer")]
    state = _run(capsys, [*argv, "--repo", str(repo)])
    commit_files(repo, {}, "explorer")
    return repo, base, model_file, state


def test_version_keys(capsys) -> None:
    assert set(_run(capsys, ["--version"])) == documented("SKILL.md", "The version command prints")


def test_explorer_status_keys(documented_repo, capsys) -> None:
    repo = documented_repo[0]
    out = _run(capsys, ["explorer-status", "--repo", str(repo)])
    assert set(out) == documented("SKILL.md", "explorer-status --repo")


def test_keep_local_and_kept_local_keys(make_repo, capsys) -> None:
    repo = make_repo({".gitignore": "data/\n", "main.py": "x = 1\n"})
    build.install_template(build.TEMPLATE_DIR, repo / "explorer")
    out = _run(capsys, ["keep-local", "--repo", str(repo)])
    assert set(out) == documented("SKILL.md", "keep-local --repo")
    status = _run(capsys, ["explorer-status", "--repo", str(repo)])
    assert set(status["kept_local"]) == documented("SKILL.md", "`kept_local` is null, or")


def test_build_keys(documented_repo) -> None:
    state = documented_repo[3]
    assert set(state) == documented("SKILL.md", "It prints the new `state.json`")


def test_verify_keys(documented_repo, capsys) -> None:
    repo = documented_repo[0]
    (repo / "db" / "store.py").write_text("# Holds x.\nx = 1\n", encoding="utf-8", newline="")
    out = _run(capsys, ["verify", "--repo", str(repo), "db/store.py"])
    assert out and all(set(entry) == documented("SKILL.md", "It prints a list of") for entry in out)


def test_commit_and_backstop_keys(documented_repo, capsys, monkeypatch) -> None:
    # The tool runs plain git: give it an identity and no global or system config, as
    # test_commit.py does, so the developer's git setup plays no part.
    monkeypatch.setenv("GIT_CONFIG_GLOBAL", os.devnull)
    monkeypatch.setenv("GIT_CONFIG_NOSYSTEM", "1")
    for role in ("AUTHOR", "COMMITTER"):
        monkeypatch.setenv(f"GIT_{role}_NAME", "test")
        monkeypatch.setenv(f"GIT_{role}_EMAIL", "test@example.com")
    repo, base = documented_repo[0], documented_repo[1]
    (repo / "db" / "store.py").write_text("# Holds x.\nx = 1\n", encoding="utf-8", newline="")
    argv = ["commit", "--repo", str(repo), "--verify-against", "HEAD", "-m", "docs", "--"]
    out = _run(capsys, [*argv, "db/store.py"])
    assert out["status"] == "ok"
    assert set(out) == documented("references/commit-protocol.md", "The command prints JSON:")
    out = _run(capsys, ["backstop", "--repo", str(repo), "--base", base])
    assert set(out) == documented("references/commit-protocol.md", "## Branch backstop")


def test_commit_error_shape_is_the_one_the_skill_allows(
    documented_repo, capsys, monkeypatch
) -> None:
    import document_repo.commit as commit_mod

    def broken(*args: object, **kwargs: object) -> None:
        raise RuntimeError("boom")

    monkeypatch.setattr(commit_mod, "commit_paths", broken)
    repo = documented_repo[0]
    argv = ["commit", "--repo", str(repo), "--no-content-check", "-m", "x", "--", "a.md"]
    out = _run(capsys, argv, codes=(2,))
    allowed = documented("references/commit-protocol.md", "The command prints JSON:")
    assert set(out) == {"status", "detail"} <= allowed
    assert "only `status` and `detail`" in _doc("SKILL.md")


def test_changes_keys(documented_repo, commit_files, capsys) -> None:
    repo = documented_repo[0]
    commit_files(repo, {"db/store.py": "x = 2\n"}, "code")
    out = _run(capsys, ["changes", "--repo", str(repo)])
    rows = documented_table("references/update-mode.md", "| Report key |")
    assert set(out) == {key for row in rows for key in _ticked(row[0])}
    entry = documented("references/update-mode.md", "| `changed_files` |")
    assert out["changed_files"] and all(set(c) == entry for c in out["changed_files"])


def test_remap_keys(documented_repo, capsys) -> None:
    repo, _, model_file, _ = documented_repo
    out = _run(capsys, ["remap", "--model", str(model_file), "--repo", str(repo)])
    assert set(out) == documented("SKILL.md", "move the model's line numbers to the commented code")


def test_traps_keys(make_repo, capsys) -> None:
    repo = make_repo({"a.py": "# Traps: a bare run deletes the cache.\nx = 1\n"})
    out = _run(capsys, ["traps", "--repo", str(repo)])
    assert out and all(set(t) == documented("SKILL.md", "The file holds") for t in out)


def test_manifest_file_keys(documented_repo) -> None:
    manifest = json.loads(
        (documented_repo[0] / "explorer/data/manifest.json").read_text(encoding="utf-8")
    )
    contract = "references/explorer-contract.md"
    assert set(manifest) == documented(contract, "| `manifest.json` |")
    entry = documented(contract, "one `{")
    assert manifest["entries"] and all(set(e) == entry for e in manifest["entries"])


# --- stderr fragments the skill matches ----------------------------------------------------------


def _source_text() -> str:
    return "\n".join(p.read_text(encoding="utf-8") for p in sorted(SRC_DIR.glob("*.py")))


def test_every_changes_message_the_skill_matches_is_in_the_tool() -> None:
    rows = documented_table("references/update-mode.md", "| Message contains |")
    fragments = [f for row in rows for f in _ticked(row[0])]
    assert "is not in this repository's history" in fragments
    source = _source_text()
    missing = [f for f in fragments if f not in source]
    assert not missing, f"update-mode.md matches stderr text the tool never writes: {missing}"


def test_the_history_fragment_is_what_changes_prints(make_repo, git, capsys) -> None:
    rows = documented_table("references/update-mode.md", "| Message contains |")
    fragment = _ticked(rows[0][0])[0]
    repo = make_repo({"a.py": "x = 1\n"})
    data = repo / "explorer" / "data"
    data.mkdir(parents=True)
    (data / "state.json").write_text(
        json.dumps({"source_commit": "f" * 40}), encoding="utf-8", newline=""
    )
    (data / "model.json").write_text(json.dumps({"modules": []}), encoding="utf-8", newline="")
    git(repo, "add", "-A")
    git(repo, "commit", "-q", "-m", "inputs")
    assert main(["changes", "--repo", str(repo)]) == 2
    assert fragment in capsys.readouterr().err


# --- the parser itself must be able to fail ------------------------------------------------------


@pytest.mark.parametrize(
    "check",
    [
        lambda: documented("SKILL.md", "no such anchor in the text"),
        lambda: documented_table("references/update-mode.md", "| No such header |"),
    ],
)
def test_a_missing_anchor_fails_loudly(check: Callable[[], object]) -> None:
    with pytest.raises((ValueError, StopIteration)):
        check()


def test_run_lock_keys(make_repo, git, capsys) -> None:
    """``begin`` and ``end`` print exactly the key set SKILL.md names: an extra key, or a missing
    one, fails here (the skill stops on a key its text does not name)."""
    repo = make_repo({"a.py": "x = 1\n"})
    run_dir = run_dir_of(repo)
    ended = _run(capsys, ["end", "--repo", str(repo), "--run-dir", str(run_dir)])
    assert set(ended) == documented("SKILL.md", "`end` prints")
    # The lock is free again, and the run branch is behind HEAD's tree: a second begin on a
    # new branch is the same call the skill makes.
    argv = ["begin", "--repo", str(repo), "--run-dir", str(run_dir), "--branch", "docs/second"]
    begun = _run(capsys, argv)
    assert set(begun) == documented("SKILL.md", "The run lock. `begin` prints")
    aborted = _run(capsys, ["end", "--repo", str(repo), "--run-dir", str(run_dir), "--abort"])
    assert set(aborted) == documented("SKILL.md", "`end` prints")
    assert aborted["aborted"] is True


def test_restore_keys(make_repo, capsys) -> None:
    """``restore`` prints exactly the key set SKILL.md names, for both forms the skill uses."""
    repo = make_repo({"a.py": "x = 1\n"})
    (repo / "a.py").write_text("x = 2\n", encoding="utf-8", newline="")
    anchor = "**Restores go through the tool.**"
    out = _run(capsys, ["restore", "--repo", str(repo), "--staged", "--", "."])
    assert set(out) == documented("SKILL.md", anchor) and out["staged_only"] is True
    out = _run(capsys, ["restore", "--repo", str(repo), "--", "a.py"])
    assert set(out) == documented("SKILL.md", anchor) and out["staged_only"] is False


def test_skill_restores_only_through_the_tool() -> None:
    """No restore in the skill text uses git checkout or git restore, which run the target's
    post-checkout and post-index-change hooks; and every git status skips the index refresh
    that runs post-index-change."""
    texts = [SKILL_DIR / "SKILL.md", *(SKILL_DIR / "references").glob("*.md")]
    for path in texts:
        text = path.read_text(encoding="utf-8")
        assert not re.search(r"git -C \S+ (?:checkout|restore|switch)\b", text), path.name
        for found in re.finditer(r"git -C \S+ ([^`\n]*?)\bstatus\b", text):
            assert "--no-optional-locks" in found.group(1), (path.name, found.group(0))


def test_skill_documents_every_writer_with_run_dir() -> None:
    """Every writer invocation in the skill text passes ``--run-dir`` (derived from WRITERS)."""
    pattern = re.compile(
        r"(?:\"\$TOOL\"|\"\{TOOL\}\") (" + "|".join(sorted(WRITERS)) + r")\b([^`\n]*)"
    )
    seen = 0
    for path in [SKILL_DIR / "SKILL.md", *(SKILL_DIR / "references").glob("*.md")]:
        for found in pattern.finditer(path.read_text(encoding="utf-8")):
            seen += 1
            assert "--run-dir" in found.group(2) or "--validate-only" in found.group(2), (
                path.name,
                found.group(0),
            )
    assert seen >= 8


def test_typescript_check_keys(make_repo, capsys) -> None:
    repo = make_repo({"a.ts": "export const x = 1;\n"})
    out = _run(capsys, ["typescript-check", "--repo", str(repo)])
    assert set(out) == documented("SKILL.md", "typescript-check --repo")
    assert isinstance(out["typescript_available"], bool)
