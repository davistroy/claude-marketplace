"""The content-addressed manifest: --update after a squash or rebase merge of the docs branch."""

from __future__ import annotations

import hashlib
import json
import os
import subprocess
from collections.abc import Callable
from pathlib import Path
from typing import Any

import pytest

from conftest import GIT, GIT_ENV, RUN_BRANCH, locked, run_dir_of
from document_repo import build
from document_repo import manifest as manifest_mod
from document_repo.changes import compute_changes
from document_repo.cli import main
from document_repo.manifest import (
    MANIFEST_FILE,
    Entry,
    load_manifest,
    manifest_bytes,
    manifest_matches,
    parse_manifest,
    read_manifest_file,
    record_manifest,
    tree_entries,
    validate_manifest,
)
from document_repo.remap import RemapError, remap_model
from document_repo.verify import verify_blob_ids

FIXTURE = Path(__file__).parent / "fixtures" / "sample_model.json"
ROUTES = (
    "import x\n"
    + "\n" * 10
    + "async def create_note(body):\n    row = await db.insert(body)\n    return row\n"
)
COMMENTED = ROUTES.replace("async def", "# Why: one insert per request.\nasync def")
ROUTES_PATH = "src/api/routes.py"
STORE = "db/store.py"


def _model(sha: str) -> dict[str, Any]:
    model: dict[str, Any] = json.loads(FIXTURE.read_text(encoding="utf-8"))
    model["meta"]["source_commit"] = sha
    return model


def _head(git: Callable[..., str], repo: Path) -> str:
    return git(repo, "rev-parse", "HEAD").strip()


def _present(repo: Path, git: Callable[..., str], sha: str) -> bool:
    try:
        git(repo, "cat-file", "-e", f"{sha}^{{commit}}")
    except subprocess.CalledProcessError:
        return False
    return True


@pytest.fixture
def make_repo(
    make_repo: Callable[[dict[str, str | bytes]], Path],
) -> Callable[[dict[str, str | bytes]], Path]:
    """Every repository here is one a run has begun on, so ``build`` writes into it (D79)."""
    return locked(make_repo)


def _build(repo: Path, model: dict[str, Any], tmp_path: Path, capsys, *, with_repo: bool = True):
    model_file = tmp_path / f"model-{model['meta']['source_commit'][:8]}.json"
    model_file.write_text(json.dumps(model), encoding="utf-8", newline="")
    argv = ["build", "--model", str(model_file), "--explorer-dir", str(repo / "explorer")]
    argv += ["--run-dir", str(run_dir_of(repo))]
    code = main([*argv, *(["--repo", str(repo)] if with_repo else [])])
    out = capsys.readouterr()
    assert code == 0, out.err
    return json.loads(out.out)


@pytest.fixture
def squashed(make_repo, git, commit_files, tmp_path, capsys):
    """A docs branch built and committed, squash-merged, deleted, pruned, and cloned fresh.

    Returns ``(clone, docs_sha, original)``. After the squash the docs commit is on no ref; the
    reflog is expired and gc prunes it, and ``--no-local`` makes the clone copy only reachable
    objects, as a clone from a forge does.
    """
    repo = make_repo({ROUTES_PATH: ROUTES, STORE: "x = 1\n", "README.md": "# demo\n"})
    # make_repo ran begin, which created the docs branch RUN_BRANCH and switched to it.
    docs_sha = commit_files(repo, {ROUTES_PATH: COMMENTED, STORE: "# Holds x.\nx = 1\n"}, "docs")
    state = _build(repo, _model(docs_sha), tmp_path, capsys)
    assert set(state) == build.MANIFEST_STATE_KEYS
    commit_files(repo, {}, "docs: add interactive project explorer")
    # A fix pushed to the PR after the docs run: the docs-run blob of db/store.py is then on no
    # commit the squash keeps.
    commit_files(repo, {STORE: "# Holds x.\nx = 2\n"}, "fix")
    git(repo, "switch", "-q", "main")
    git(repo, "merge", "-q", "--squash", RUN_BRANCH)
    git(repo, "commit", "-q", "-m", "Document the repo (#1)")
    git(repo, "branch", "-q", "-D", RUN_BRANCH)
    git(repo, "reflog", "expire", "--expire=now", "--expire-unreachable=now", "--all")
    git(repo, "gc", "-q", "--prune=now")
    assert len(git(repo, "rev-list", "--parents", "-n1", "HEAD").split()) == 2  # single parent
    clone = tmp_path / "clone"
    git(tmp_path, "clone", "-q", "--no-local", str(repo), str(clone))
    return clone, docs_sha, repo


def test_the_docs_commit_is_gone_after_the_squash(squashed, git) -> None:
    clone, docs_sha, original = squashed
    assert not _present(clone, git, docs_sha)
    assert not _present(original, git, docs_sha)


def test_changes_after_a_squash_merge_uses_the_manifest(squashed, git, commit_files, capsys):
    clone, docs_sha, _ = squashed
    assert main(["changes", "--repo", str(clone)]) == 0
    report = json.loads(capsys.readouterr().out)
    assert report["since"] == docs_sha and report["anchor"] == "manifest"
    # The PR fix changed db/store.py after the build, so its recorded blob never reached main:
    # it cannot be proven comment-only and counts as changed.
    assert report["missing_blobs"] == [STORE]
    assert report["changed_files"] == [{"status": "M", "path": STORE}]
    assert report["affected_modules"] == ["db"]
    assert report["comment_only_files"] == []

    # A comment-only edit since the docs still passes, proven against the recorded blob.
    commit_files(clone, {ROUTES_PATH: "# Routes for notes.\n" + COMMENTED}, "comment")
    assert main(["changes", "--repo", str(clone)]) == 0
    report = json.loads(capsys.readouterr().out)
    assert report["comment_only_files"] == [ROUTES_PATH]
    assert ROUTES_PATH not in report["before_blobs"]
    assert report["affected_modules"] == ["db"]

    # A real code change is still detected.
    code_change = "# Routes for notes.\n" + COMMENTED.replace("return row", "return None")
    commit_files(clone, {ROUTES_PATH: code_change}, "code")
    assert main(["changes", "--repo", str(clone)]) == 0
    report = json.loads(capsys.readouterr().out)
    assert report["comment_only_files"] == []
    assert report["affected_modules"] == ["db", "src-api"]
    recorded = next(
        e["oid"]
        for e in json.loads((clone / "explorer/data" / MANIFEST_FILE).read_text(encoding="utf-8"))[
            "entries"
        ]
        if e["path"] == ROUTES_PATH
    )
    assert report["before_blobs"][ROUTES_PATH] == recorded
    # The commenter's diff works without the docs commit.
    diff = git(clone, "diff", recorded, f"HEAD:{ROUTES_PATH}")
    assert "-    return row" in diff and "+    return None" in diff


def test_remap_after_a_squash_merge_reads_the_recorded_blobs(
    squashed, git, commit_files, tmp_path, capsys
) -> None:
    clone, docs_sha, _ = squashed
    base = tmp_path / "base-model.json"
    base.write_bytes((clone / "explorer/data/model.json").read_bytes())
    commit_files(clone, {ROUTES_PATH: "# Routes for notes.\n" + COMMENTED}, "comment")
    argv = ["remap", "--model", str(base), "--repo", str(clone), "--to", "HEAD"]
    assert main(argv) == 2  # the docs commit is gone: without the manifest it cannot map
    assert "is not a commit" in capsys.readouterr().err
    manifest = str(clone / "explorer/data" / MANIFEST_FILE)
    assert main([*argv, "--manifest", manifest]) == 0
    assert json.loads(capsys.readouterr().out) == {"warnings": []}
    moved = json.loads(base.read_text(encoding="utf-8"))
    assert moved["meta"]["source_commit"] == _head(git, clone)
    assert moved["modules"][1]["interface"][0]["line"] == 13  # one comment line above it
    step = moved["flows"][0]["steps"][0]
    assert (step["line_start"], step["line_end"]) == (13, 15)


def test_a_v1_explorer_after_a_squash_merge_still_refuses(squashed, git, capsys) -> None:
    clone, docs_sha, _ = squashed
    data = clone / "explorer" / "data"
    state = json.loads((data / "state.json").read_text(encoding="utf-8"))
    del state["manifest_hash"]
    (data / "state.json").write_text(
        json.dumps(state, indent=2) + "\n", encoding="utf-8", newline=""
    )
    (data / MANIFEST_FILE).unlink()
    git(clone, "commit", "-q", "-am", "an explorer from before manifests")
    assert main(["changes", "--repo", str(clone)]) == 2
    assert "is not in this repository's history" in capsys.readouterr().err


# --- the v1 fallback: no manifest, the commit is the base -------------------------------------


#: A commit this repository never had: the manifest is then the only base, as after a squash
#: merge, so a test can hand it entries no real tree holds.
GONE = "f" * 40


def _gone(manifest: dict[str, Any]) -> dict[str, Any]:
    manifest["source_commit"] = GONE
    return manifest


def test_without_a_manifest_the_commit_is_the_base(make_repo, git, commit_files) -> None:
    repo = make_repo({"a.py": "x = 1\n", "b.py": "y = 1\n"})
    since = _head(git, repo)
    old_a = git(repo, "rev-parse", "HEAD:a.py").strip()
    old_b = git(repo, "rev-parse", "HEAD:b.py").strip()
    git(repo, "mv", "b.py", "c.py")
    commit_files(repo, {"a.py": "x = 2\n"})
    modules = {"modules": [{"id": "r", "path": "."}]}
    report = compute_changes(repo, {"source_commit": since}, modules)
    assert report["anchor"] == "commit" and report["missing_blobs"] == []
    assert report["before_blobs"] == {"a.py": old_a, "c.py": old_b}  # a rename: by its new path


def test_a_manifest_for_another_commit_is_refused(make_repo, git) -> None:
    repo = make_repo({"a.py": "x = 1\n"})
    since = _head(git, repo)
    manifest = record_manifest(repo, since)
    manifest["source_commit"] = "f" * 40
    with pytest.raises(ValueError, match="another commit"):
        compute_changes(repo, {"source_commit": since}, {"modules": []}, manifest)


def test_manifest_changes_report_adds_deletes_and_type_changes(
    make_repo, git, commit_files
) -> None:
    repo = make_repo({"a.py": "x = 1\n", "b.py": "y = 1\n", "c.sh": "echo\n", "d.py": "z = 1\n"})
    since = _head(git, repo)
    manifest = record_manifest(repo, since)
    git(repo, "rm", "-q", "b.py")
    (repo / "c.sh").unlink()
    os.symlink("a.py", repo / "c.sh")
    (repo / "d.py").chmod(0o755)
    git(repo, "update-index", "--chmod=+x", "d.py")
    commit_files(repo, {"e.py": "w = 1\n", "README.md": "# r\n"})
    report = compute_changes(
        repo, {"source_commit": since}, {"modules": [{"id": "r", "path": "."}]}, manifest
    )
    assert {c["path"]: c["status"] for c in report["changed_files"]} == {
        "b.py": "D",
        "c.sh": "T",
        "d.py": "M",
        "e.py": "A",
    }
    assert report["removed_files"] == ["b.py"] and report["comment_only_files"] == []


def test_a_missing_recorded_blob_is_never_comment_only(make_repo, git, commit_files) -> None:
    repo = make_repo({"a.py": "x = 1\n", "notes.txt": "n\n"})
    since = _head(git, repo)
    manifest = _gone(record_manifest(repo, since))
    for entry in manifest["entries"]:
        entry["oid"] = "e" * 40  # objects this repository never had
    report = compute_changes(
        repo, {"source_commit": GONE}, {"modules": [{"id": "r", "path": "."}]}, manifest
    )
    assert report["missing_blobs"] == ["a.py", "notes.txt"]
    assert report["comment_only_files"] == [] and report["affected_modules"] == ["r"]


def test_a_submodule_entry_is_never_read(make_repo, git, commit_files) -> None:
    repo = make_repo({"a.py": "x = 1\n"})
    sub_sha = "1" * 40
    (repo / "sub").mkdir()  # an uninitialised submodule: an empty directory, a clean tree
    git(repo, "update-index", "--add", "--cacheinfo", f"160000,{sub_sha},sub")
    git(repo, "commit", "-q", "-m", "submodule")
    since = _head(git, repo)
    manifest = record_manifest(repo, since)
    assert {"path": "sub", "mode": "160000", "oid": sub_sha} in manifest["entries"]
    git(repo, "update-index", "--cacheinfo", f"160000,{'2' * 40},sub")
    git(repo, "commit", "-q", "-m", "move the pointer")
    report = compute_changes(
        repo, {"source_commit": since}, {"modules": [{"id": "r", "path": "."}]}, manifest
    )
    assert report["changed_files"] == [{"status": "M", "path": "sub"}]
    assert report["missing_blobs"] == []


def test_a_changed_path_that_is_not_utf8_is_refused(make_repo, git) -> None:
    repo = make_repo({"a.py": "x = 1\n"})
    since = _head(git, repo)
    manifest = _gone(record_manifest(repo, since))
    manifest["entries"].insert(0, {"path": "\udcff.py", "mode": "100644", "oid": "e" * 40})
    with pytest.raises(ValueError, match="not valid UTF-8"):
        compute_changes(repo, {"source_commit": GONE}, {"modules": []}, manifest)


# --- recording and validating ------------------------------------------------------------------


def test_record_manifest_skips_the_explorer_and_keeps_everything_else(make_repo, git) -> None:
    repo = make_repo(
        {"a.py": "x\n", "explorer/data/model.json": "{}\n", "src/explorer/b.py": "y\n", "R.md": "#"}
    )
    manifest = record_manifest(repo, "HEAD")
    assert manifest["source_commit"] == _head(git, repo)
    assert [e["path"] for e in manifest["entries"]] == ["R.md", "a.py", "src/explorer/b.py"]
    assert validate_manifest(manifest) == []
    assert parse_manifest(manifest_bytes(manifest), "m") == manifest


@pytest.mark.parametrize("ref", ["nope", "-x", "", "HEAD:a.py"])
def test_record_manifest_refuses_what_is_not_a_commit(make_repo, ref: str) -> None:
    repo = make_repo({"a.py": "x\n"})
    with pytest.raises(ValueError, match="is not a commit"):
        record_manifest(repo, ref)


def test_a_path_that_is_not_utf8_round_trips(make_repo, git, tmp_path) -> None:
    repo = make_repo({"a.py": "x\n"})
    blob = git(repo, "rev-parse", "HEAD:a.py").strip()
    # Through stdin, not argv: a Windows command line is UTF-16 and cannot carry the byte 0xff.
    subprocess.run(
        [*GIT, "-C", str(repo), "update-index", "--index-info"],
        input=b"100644 " + blob.encode() + b"\tb\xff.py\n",
        check=True,
        env=GIT_ENV,
    )
    git(repo, "commit", "-q", "-m", "odd name")
    manifest = record_manifest(repo, "HEAD")
    data = manifest_bytes(manifest)
    assert b"\\udcff" in data
    assert parse_manifest(data, "m") == manifest


def _valid() -> dict[str, Any]:
    return {
        "manifest_version": 1,
        "source_commit": "a" * 40,
        "entries": [
            {"path": "a.py", "mode": "100644", "oid": "b" * 40},
            {"path": "b/c.py", "mode": "100755", "oid": "c" * 40},
        ],
    }


def _mutate(change: Callable[[dict[str, Any]], Any]) -> dict[str, Any]:
    manifest = _valid()
    change(manifest)
    return manifest


@pytest.mark.parametrize(
    "manifest,message",
    [
        ([], "expected a JSON object"),
        (_mutate(lambda m: m.update(extra=1)), "unknown field 'extra'"),
        (_mutate(lambda m: m.pop("entries")), "missing 'entries'"),
        (_mutate(lambda m: m.update(manifest_version=2)), "manifest_version must be 1"),
        (_mutate(lambda m: m.update(manifest_version=True)), "manifest_version must be 1"),
        (_mutate(lambda m: m.update(source_commit="HEAD")), "not a full lowercase commit"),
        (_mutate(lambda m: m.update(source_commit="A" * 40)), "not a full lowercase commit"),
        (_mutate(lambda m: m.update(entries={})), "entries must be a list"),
        (_mutate(lambda m: m["entries"].append([])), "expected exactly the keys"),
        (_mutate(lambda m: m["entries"][0].update(x=1)), "expected exactly the keys"),
        (_mutate(lambda m: m["entries"][0].update(path="/a.py")), "unsafe path"),
        (_mutate(lambda m: m["entries"][0].update(path="../a.py")), "unsafe path"),
        (_mutate(lambda m: m["entries"][0].update(path="a//b")), "unsafe path"),
        (_mutate(lambda m: m["entries"][0].update(path="./a")), "unsafe path"),
        (_mutate(lambda m: m["entries"][0].update(path="a\\b")), "unsafe path"),
        (_mutate(lambda m: m["entries"][0].update(path="a\0b")), "unsafe path"),
        (_mutate(lambda m: m["entries"][0].update(path="")), "unsafe path"),
        (_mutate(lambda m: m["entries"][0].update(path=3)), "unsafe path"),
        (
            _mutate(lambda m: m["entries"][0].update(path="explorer/app.js")),
            "unsafe path",
        ),
        (_mutate(lambda m: m["entries"][0].update(path="z.py")), "is not sorted"),
        (_mutate(lambda m: m["entries"][1].update(path="a.py")), "is not sorted"),
        (_mutate(lambda m: m["entries"][0].update(mode="040000")), "unknown mode"),
        (_mutate(lambda m: m["entries"][0].update(oid="b" * 39)), "not a full lowercase object"),
        (_mutate(lambda m: m["entries"][0].update(oid="B" * 40)), "not a full lowercase object"),
        (_mutate(lambda m: m["entries"][0].update(oid=None)), "not a full lowercase object"),
        (_mutate(lambda m: m["entries"][0].update(oid="b" * 64)), "not the hash length"),
    ],
)
def test_validate_manifest_rejects(manifest: Any, message: str) -> None:
    errors = validate_manifest(manifest)
    assert any(message in e for e in errors), errors


def test_validate_manifest_accepts_a_sha256_repository() -> None:
    manifest = _valid()
    manifest["source_commit"] = "a" * 64
    for entry in manifest["entries"]:
        entry["oid"] = "b" * 64
    assert validate_manifest(manifest) == []


@pytest.mark.parametrize(
    "data,message",
    [
        (b'{"a": 1, "a": 2}', "duplicate key"),
        (b"{not json", "Expecting"),
        (b"\xff\xfe", "codec"),
        (b"[" * 100000 + b"]" * 100000, "recursion"),
        (b"{}", "is invalid"),
    ],
)
def test_parse_manifest_refuses(data: bytes, message: str) -> None:
    with pytest.raises(ValueError, match=message):
        parse_manifest(data, "manifest.json")


def test_tree_entries_reports_git_failure(make_repo) -> None:
    repo = make_repo({"a.py": "x\n"})
    with pytest.raises(ValueError, match="ls-tree failed"):
        tree_entries(repo, "f" * 40)


@pytest.mark.parametrize(
    "stdout,message",
    [
        (b"100644 blob " + b"a" * 40 + b"\tx", "cut off"),
        (b"100644 blob\tx\0", "unexpected git ls-tree output"),
        (b"100644 blob " + b"a" * 40 + b"\t\0", "unexpected git ls-tree output"),
        (b"100644 tree " + b"a" * 40 + b"\tx\0", "unexpected git ls-tree entry"),
        (b"100644 blob xyz\tx\0", "unexpected git ls-tree entry"),
    ],
)
def test_tree_entries_refuses_output_it_cannot_read(monkeypatch, stdout: bytes, message) -> None:
    done = subprocess.CompletedProcess([], 0, stdout, b"")
    monkeypatch.setattr(manifest_mod, "_git", lambda *a, **k: done)
    with pytest.raises(ValueError, match=message):
        tree_entries(Path("."), "HEAD")


def test_entry_kinds() -> None:
    assert Entry("100644", "a").kind == Entry("100755", "a").kind == "file"
    assert Entry("120000", "a").kind == "link" and Entry("160000", "a").kind == "submodule"


# --- reading what the state vouches for ---------------------------------------------------------


def _data_dir(tmp_path: Path, manifest: dict[str, Any]) -> tuple[Path, dict[str, Any]]:
    data = tmp_path / "data"
    data.mkdir()
    raw = manifest_bytes(manifest)
    (data / MANIFEST_FILE).write_bytes(raw)
    state = {"source_commit": manifest["source_commit"], "manifest_hash": _sha(raw)}
    return data, state


def _sha(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def test_load_manifest_returns_none_for_a_state_from_before_manifests(tmp_path) -> None:
    assert load_manifest(tmp_path, {"source_commit": "a" * 40}) is None


def test_load_manifest_accepts_a_crlf_checkout(tmp_path) -> None:
    data, state = _data_dir(tmp_path, _valid())
    path = data / MANIFEST_FILE
    path.write_bytes(path.read_bytes().replace(b"\n", b"\r\n"))
    assert load_manifest(data, state) == _valid()
    state["source_commit"] = "A" * 40  # an uppercase hash in the state is the same commit
    assert load_manifest(data, state) == _valid()


@pytest.mark.parametrize(
    "breakage,message",
    [
        (lambda d, s: (d / MANIFEST_FILE).unlink(), "missing or does not match"),
        (
            lambda d, s: (d / MANIFEST_FILE).write_text("{}\n", encoding="utf-8", newline=""),
            "missing or does not match",
        ),
        (lambda d, s: s.update(manifest_hash=7), "missing or does not match"),
        (lambda d, s: s.update(source_commit="c" * 40), "describes commit"),
        (lambda d, s: s.update(source_commit=None), "describes commit"),
    ],
)
def test_load_manifest_fails_closed(tmp_path, breakage, message: str) -> None:
    data, state = _data_dir(tmp_path, _valid())
    breakage(data, state)
    with pytest.raises(ValueError, match=message):
        load_manifest(data, state)


def test_load_manifest_refuses_a_vouched_but_invalid_manifest(tmp_path) -> None:
    bad = _valid()
    bad["entries"].reverse()
    data, state = _data_dir(tmp_path, bad)
    with pytest.raises(ValueError, match="is not sorted"):
        load_manifest(data, state)


def test_read_manifest_file_refuses_what_is_not_a_manifest_file(tmp_path, monkeypatch) -> None:
    # The OS's own words: "No such file" on POSIX, "cannot find the file" on Windows.
    with pytest.raises(ValueError, match="No such file|cannot find the file"):
        read_manifest_file(tmp_path / "none.json")
    (tmp_path / "dir").mkdir()
    with pytest.raises(ValueError, match="not a regular file"):
        read_manifest_file(tmp_path / "dir")
    real = tmp_path / "m.json"
    real.write_bytes(manifest_bytes(_valid()))
    (tmp_path / "link.json").symlink_to(real)
    with pytest.raises(ValueError, match="not a regular file"):
        read_manifest_file(tmp_path / "link.json")
    assert not manifest_matches(tmp_path / "link.json", _sha(real.read_bytes()))
    monkeypatch.setattr(manifest_mod, "MANIFEST_SIZE_CAP", 10)
    with pytest.raises(ValueError, match="so it is not a manifest"):
        read_manifest_file(real)


def test_read_manifest_file_reports_a_read_error(tmp_path, monkeypatch) -> None:
    real = tmp_path / "m.json"
    real.write_bytes(manifest_bytes(_valid()))

    def broken(self: Path) -> bytes:
        raise PermissionError("denied")

    monkeypatch.setattr(Path, "read_bytes", broken)
    with pytest.raises(ValueError, match="denied"):
        read_manifest_file(real)


# --- build: owned, hashed and exempt like model.json ---------------------------------------------


def test_build_with_a_repo_writes_a_vouched_manifest(make_repo, git, tmp_path, capsys) -> None:
    repo = make_repo({ROUTES_PATH: ROUTES})
    state = _build(repo, _model(_head(git, repo)), tmp_path, capsys)
    data = repo / "explorer" / "data"
    raw = (data / MANIFEST_FILE).read_bytes()
    assert state["manifest_hash"] == _sha(raw)
    assert json.loads((data / "state.json").read_text(encoding="utf-8")) == state
    assert build.is_our_explorer(repo / "explorer")
    assert build.foreign_files(build.TEMPLATE_DIR, repo / "explorer") == []
    from document_repo.verify import is_exempt

    assert is_exempt(f"explorer/data/{MANIFEST_FILE}", repo)


def test_build_without_a_repo_removes_a_stale_manifest(make_repo, git, tmp_path, capsys) -> None:
    repo = make_repo({ROUTES_PATH: ROUTES})
    _build(repo, _model(_head(git, repo)), tmp_path, capsys)
    state = _build(repo, _model(_head(git, repo)), tmp_path, capsys, with_repo=False)
    assert set(state) == build.STATE_KEYS
    assert not (repo / "explorer" / "data" / MANIFEST_FILE).exists()
    assert build.is_our_explorer(repo / "explorer")


@pytest.mark.parametrize(
    "tamper",
    [
        lambda d: (d / MANIFEST_FILE).write_text("{}\n", encoding="utf-8", newline=""),
        lambda d: (d / MANIFEST_FILE).unlink(),
        lambda d: _replace_with_link(d / MANIFEST_FILE),
    ],
)
def test_a_manifest_the_state_does_not_vouch_for_is_not_ours(
    make_repo, git, tmp_path, capsys, tamper
) -> None:
    repo = make_repo({ROUTES_PATH: ROUTES})
    _build(repo, _model(_head(git, repo)), tmp_path, capsys)
    tamper(repo / "explorer" / "data")
    assert not build.is_our_explorer(repo / "explorer")


def _replace_with_link(path: Path) -> None:
    copy = path.with_name("elsewhere.json")
    copy.write_bytes(path.read_bytes())
    path.unlink()
    path.symlink_to(copy)


def test_a_manifest_beside_a_state_without_manifest_hash_is_not_ours(
    make_repo, git, tmp_path, capsys
) -> None:
    repo = make_repo({ROUTES_PATH: ROUTES})
    _build(repo, _model(_head(git, repo)), tmp_path, capsys, with_repo=False)
    (repo / "explorer" / "data" / MANIFEST_FILE).write_bytes(manifest_bytes(_valid()))
    assert not build.is_our_explorer(repo / "explorer")


def test_a_reindented_manifest_stays_ours(make_repo, git, tmp_path, capsys) -> None:
    repo = make_repo({ROUTES_PATH: ROUTES})
    _build(repo, _model(_head(git, repo)), tmp_path, capsys)
    path = repo / "explorer" / "data" / MANIFEST_FILE
    path.write_text(
        json.dumps(json.loads(path.read_text(encoding="utf-8")), indent=4),
        encoding="utf-8",
        newline="",
    )
    assert build.is_our_explorer(repo / "explorer")


@pytest.mark.parametrize("value", [7, None])
def test_a_state_with_a_non_string_manifest_hash_is_not_a_build_state(tmp_path, value) -> None:
    data = tmp_path / "data"
    data.mkdir()
    state = {k: "x" for k in build.MANIFEST_STATE_KEYS}
    state["manifest_hash"] = value
    (data / "state.json").write_text(json.dumps(state), encoding="utf-8", newline="")
    assert build._build_state(data) is None


def test_write_explorer_data_refuses_a_bad_manifest(make_repo, git, tmp_path) -> None:
    repo = make_repo({ROUTES_PATH: ROUTES})
    model = _model(_head(git, repo))
    good = record_manifest(repo, "HEAD")
    with pytest.raises(ValueError, match="manifest is invalid"):
        build.write_explorer_data(model, tmp_path / "out", {**good, "entries": {}})
    other = {**good, "source_commit": "f" * 40}
    with pytest.raises(ValueError, match="manifest describes"):
        build.write_explorer_data(model, tmp_path / "out", other)
    assert not (tmp_path / "out").exists()


@pytest.mark.parametrize("where", ["subdir", "nowhere"])
def test_cli_build_refuses_a_repo_that_is_not_a_top_level(
    make_repo, git, tmp_path, capsys, where
) -> None:
    repo = make_repo({ROUTES_PATH: ROUTES})
    model_file = tmp_path / "model.json"
    model_file.write_text(json.dumps(_model(_head(git, repo))), encoding="utf-8", newline="")
    target = repo / "src" if where == "subdir" else tmp_path / "plain"
    target.mkdir(exist_ok=True)
    argv = ["build", "--model", str(model_file), "--explorer-dir", str(repo / "explorer")]
    argv += ["--run-dir", str(run_dir_of(repo))]
    assert main([*argv, "--repo", str(target)]) == 2
    assert "top level of a git work tree" in capsys.readouterr().err
    assert not (repo / "explorer").exists()


def test_cli_build_refuses_a_source_commit_that_is_not_here(make_repo, tmp_path, capsys) -> None:
    repo = make_repo({ROUTES_PATH: ROUTES})
    model_file = tmp_path / "model.json"
    model_file.write_text(json.dumps(_model("f" * 40)), encoding="utf-8", newline="")
    argv = ["build", "--model", str(model_file), "--explorer-dir", str(repo / "explorer")]
    argv += ["--run-dir", str(run_dir_of(repo))]
    assert main([*argv, "--repo", str(repo)]) == 2
    assert "is not a commit" in capsys.readouterr().err
    assert not (repo / "explorer").exists()


# --- changes and remap through the CLI with a broken manifest ------------------------------------


def _built(make_repo, git, tmp_path, capsys) -> Path:
    repo = make_repo({ROUTES_PATH: ROUTES})
    _build(repo, _model(_head(git, repo)), tmp_path, capsys)
    git(repo, "add", "-A")
    git(repo, "commit", "-q", "-m", "explorer")
    return repo


def test_cli_changes_refuses_a_manifest_that_does_not_match(make_repo, git, tmp_path, capsys):
    repo = _built(make_repo, git, tmp_path, capsys)
    path = repo / "explorer" / "data" / MANIFEST_FILE
    path.write_text(
        path.read_text(encoding="utf-8").replace('"100644"', '"100755"'),
        encoding="utf-8",
        newline="",
    )
    git(repo, "commit", "-q", "-am", "edit the manifest")
    assert main(["changes", "--repo", str(repo)]) == 2
    assert "does not match the manifest_hash" in capsys.readouterr().err


def test_cli_changes_with_a_matching_manifest(make_repo, git, tmp_path, capsys) -> None:
    repo = _built(make_repo, git, tmp_path, capsys)
    assert main(["changes", "--repo", str(repo)]) == 0
    report = json.loads(capsys.readouterr().out)
    assert report["anchor"] == "manifest" and report["changed_files"] == []


def test_cli_remap_refuses_a_bad_manifest(make_repo, git, tmp_path, capsys) -> None:
    repo = _built(make_repo, git, tmp_path, capsys)
    model = tmp_path / "base.json"
    model.write_bytes((repo / "explorer/data/model.json").read_bytes())
    argv = ["remap", "--model", str(model), "--repo", str(repo), "--manifest"]
    # Not the file state.json vouches for: another name, or no state.json beside it.
    bad = tmp_path / "bad.json"
    bad.write_text("{}", encoding="utf-8", newline="")
    assert main([*argv, str(bad)]) == 2
    assert "the manifest.json beside the state.json" in capsys.readouterr().err
    loose = tmp_path / "loose" / MANIFEST_FILE
    loose.parent.mkdir()
    loose.write_bytes((repo / "explorer/data" / MANIFEST_FILE).read_bytes())
    assert main([*argv, str(loose)]) == 2
    assert "state.json" in capsys.readouterr().err
    # A state.json without manifest_hash vouches for no manifest.
    (loose.parent / "state.json").write_text(
        json.dumps({"source_commit": _head(git, repo)}), encoding="utf-8", newline=""
    )
    assert main([*argv, str(loose)]) == 2
    assert "vouches for no manifest" in capsys.readouterr().err
    # Edited after the build: the hash in state.json no longer matches.
    real = repo / "explorer" / "data" / MANIFEST_FILE
    real.write_text(
        real.read_text(encoding="utf-8").replace('"100644"', '"100755"'),
        encoding="utf-8",
        newline="",
    )
    assert main([*argv, str(real)]) == 2
    assert "does not match the manifest_hash" in capsys.readouterr().err
    git(repo, "checkout", "--", "explorer")
    # Vouched for, but built with another model.
    other = _model("e" * 40)
    model.write_text(json.dumps(other), encoding="utf-8", newline="")
    assert main([*argv, str(real)]) == 2
    assert "give the manifest built with this model" in capsys.readouterr().err


def test_cli_remap_reads_the_vouched_manifest(make_repo, git, tmp_path, capsys) -> None:
    repo = _built(make_repo, git, tmp_path, capsys)
    model = tmp_path / "base.json"
    model.write_bytes((repo / "explorer/data/model.json").read_bytes())
    real = repo / "explorer" / "data" / MANIFEST_FILE
    argv = ["remap", "--model", str(model), "--repo", str(repo), "--manifest", str(real)]
    assert main(argv) == 0, capsys.readouterr().err
    assert json.loads(capsys.readouterr().out) == {"warnings": []}


def test_remap_model_rejects_an_invalid_manifest(make_repo, git) -> None:
    repo = make_repo({ROUTES_PATH: ROUTES})
    with pytest.raises(RemapError, match="manifest is invalid"):
        remap_model(_model(_head(git, repo)), repo, "HEAD", {"entries": []})


def test_remap_with_a_manifest_warns_on_a_missing_blob_and_an_unlisted_file(make_repo, git) -> None:
    repo = make_repo({ROUTES_PATH: ROUTES})
    manifest = _gone(record_manifest(repo, _head(git, repo)))
    manifest["entries"][0]["oid"] = "e" * 40
    model, warnings = remap_model(_model(GONE), repo, "HEAD", manifest)
    assert any("missing from the object store" in w for w in warnings), warnings
    assert model["modules"][1]["interface"][0]["line"] == 12  # unchanged
    manifest["entries"] = []
    _, warnings = remap_model(_model(GONE), repo, "HEAD", manifest)
    assert any("not found" in w and "by its manifest" in w for w in warnings), warnings


def test_remap_with_a_manifest_does_not_read_a_symlink_entry(make_repo, git) -> None:
    repo = make_repo({ROUTES_PATH: ROUTES})
    manifest = _gone(record_manifest(repo, _head(git, repo)))
    manifest["entries"][0]["mode"] = "120000"
    _, warnings = remap_model(_model(GONE), repo, "HEAD", manifest)
    assert any("not found" in w for w in warnings), warnings


# --- verify_blob_ids ----------------------------------------------------------------------------


def _oid(git, repo: Path, spec: str) -> str:
    return git(repo, "rev-parse", spec).strip()


def test_verify_blob_ids_judges_stored_blobs(make_repo, git, commit_files) -> None:
    repo = make_repo({"a.py": "x = 1\n"})
    old = _oid(git, repo, "HEAD:a.py")
    commit_files(repo, {"a.py": "# why\nx = 1\n"})
    new = _oid(git, repo, "HEAD:a.py")
    assert verify_blob_ids(repo, "a.py", ("100644", old), ("100644", new)).ok
    commit_files(repo, {"a.py": "x = 2\n"})
    code = _oid(git, repo, "HEAD:a.py")
    assert not verify_blob_ids(repo, "a.py", ("100644", old), ("100644", code)).ok
    changed = verify_blob_ids(repo, "a.py", ("100644", old), ("100755", new))
    assert not changed.ok and "file mode changed" in changed.detail
    linked = verify_blob_ids(repo, "a.py", ("120000", old), ("100644", new))
    assert not linked.ok and "symlink" in linked.detail


def test_verify_blob_ids_fails_a_missing_blob(make_repo, git) -> None:
    repo = make_repo({"a.py": "x = 1\n"})
    new = _oid(git, repo, "HEAD:a.py")
    result = verify_blob_ids(repo, "a.py", ("100644", "e" * 40), ("100644", new))
    assert not result.ok and "missing from the object store" in result.detail


def test_verify_blob_ids_refuses_what_verify_blobs_refuses(make_repo, git, tmp_path) -> None:
    repo = make_repo({"a.py": "x = 1\n", "a.bin": "x\n"})
    oid = _oid(git, repo, "HEAD:a.py")
    assert (
        "no known comment syntax"
        in verify_blob_ids(repo, "a.bin", ("100644", oid), ("100644", oid)).detail
    )
    assert (
        "not inside a git work tree"
        in verify_blob_ids(tmp_path, "a.py", ("100644", oid), ("100644", oid)).detail
    )
    (repo / ".git" / "info" / "attributes").write_text(
        "* text eol=crlf\n", encoding="utf-8", newline=""
    )
    result = verify_blob_ids(repo, "a.py", ("100644", oid), ("100644", oid))
    assert not result.ok and "attributes outside any commit" in result.detail


def test_verify_blob_ids_fails_a_blob_that_is_not_utf8(make_repo, git) -> None:
    repo = make_repo({"a.py": b"x = '\xff'\n"})
    oid = _oid(git, repo, "HEAD:a.py")
    result = verify_blob_ids(repo, "a.py", ("100644", oid), ("100644", oid))
    assert not result.ok and "not UTF-8" in result.detail


def test_a_retargeted_symlink_named_like_code_is_a_change(make_repo, git, commit_files) -> None:
    repo = make_repo({"a.py": "x = 1\n", "b.py": "y = 1\n"})
    os.symlink("a.py", repo / "link.py")
    commit_files(repo, {})
    since = _head(git, repo)
    manifest = record_manifest(repo, since)
    (repo / "link.py").unlink()
    os.symlink("b.py", repo / "link.py")
    commit_files(repo, {})
    report = compute_changes(
        repo, {"source_commit": since}, {"modules": [{"id": "r", "path": "."}]}, manifest
    )
    assert report["changed_files"] == [{"status": "M", "path": "link.py"}]
    assert report["comment_only_files"] == []


# --- review fixes: target code under explorer/, and a manifest its commit contradicts ----------


def _to_v1(repo: Path) -> None:
    """Turn a manifest-era build into a v1 one: no manifest, no ``manifest_hash``."""
    data = repo / "explorer" / "data"
    state = json.loads((data / "state.json").read_text(encoding="utf-8"))
    del state["manifest_hash"]
    (data / "state.json").write_text(
        json.dumps(state, indent=2) + "\n", encoding="utf-8", newline=""
    )
    (data / MANIFEST_FILE).unlink()


def _changes(repo: Path, capsys) -> dict[str, Any]:
    code = main(["changes", "--repo", str(repo)])
    out = capsys.readouterr()
    assert code == 0, out.err
    return json.loads(out.out)


def test_target_code_under_explorer_is_reported_like_v1(make_repo, git, commit_files, capsys):
    """Review PoC 1: a target-owned file under explorer/ is a change in both modes."""
    repo = make_repo({ROUTES_PATH: ROUTES})
    _build(repo, _model(_head(git, repo)), repo.parent, capsys)
    commit_files(repo, {}, "explorer")
    # build refuses an explorer/ holding files it does not write, so target code there can only
    # arrive after a build, as here: a generator, and a loader beside the build's data files.
    commit_files(
        repo,
        {"explorer/tools/gen.py": "def f():\n    return 1\n", "explorer/data/loader.js": "x;\n"},
        "add code under explorer/",
    )
    assert build.is_our_explorer(repo / "explorer")
    manifest_mode = _changes(repo, capsys)
    assert manifest_mode["anchor"] == "manifest"
    expected = [
        {"status": "A", "path": "explorer/data/loader.js"},
        {"status": "A", "path": "explorer/tools/gen.py"},
    ]
    assert manifest_mode["changed_files"] == expected
    assert manifest_mode["unmapped_files"] == ["explorer/data/loader.js", "explorer/tools/gen.py"]
    _to_v1(repo)
    commit_files(repo, {}, "v1")
    v1 = _changes(repo, capsys)
    assert v1["anchor"] == "commit"
    for key in ("changed_files", "unmapped_files", "affected_modules", "removed_files"):
        assert v1[key] == manifest_mode[key], key


def test_a_manifest_records_target_files_under_explorer(make_repo, git) -> None:
    repo = make_repo({"a.py": "x\n", "explorer/tools/gen.py": "y\n", "explorer/app.js": "z\n"})
    manifest = record_manifest(repo, "HEAD")
    assert [e["path"] for e in manifest["entries"]] == ["a.py", "explorer/tools/gen.py"]
    assert validate_manifest(manifest) == []
    every = tree_entries(repo, _head(git, repo), build_output=True)
    assert "explorer/app.js" in every


def test_the_build_output_still_never_counts(make_repo, git, commit_files, capsys) -> None:
    repo = make_repo({ROUTES_PATH: ROUTES})
    _build(repo, _model(_head(git, repo)), repo.parent, capsys)
    commit_files(repo, {}, "explorer")
    # A rebuild rewrites the build's own files: never a change, in either mode.
    _build(repo, _model(_head(git, repo)), repo.parent, capsys)
    commit_files(repo, {}, "rebuild")
    report = _changes(repo, capsys)
    assert report["anchor"] == "manifest" and report["changed_files"] == []


def _forge(repo: Path, git, path: str, oid: str) -> None:
    """Point the manifest's entry for ``path`` at ``oid`` and re-vouch for it in state.json."""
    data = repo / "explorer" / "data"
    manifest = json.loads((data / MANIFEST_FILE).read_text(encoding="utf-8"))
    for entry in manifest["entries"]:
        if entry["path"] == path:
            entry["oid"] = oid
    raw = manifest_bytes(manifest)
    (data / MANIFEST_FILE).write_bytes(raw)
    state = json.loads((data / "state.json").read_text(encoding="utf-8"))
    state["manifest_hash"] = _sha(raw)
    (data / "state.json").write_text(
        json.dumps(state, indent=2) + "\n", encoding="utf-8", newline=""
    )


def test_a_forged_manifest_is_refused_while_its_commit_exists(
    make_repo, git, commit_files, tmp_path, capsys
) -> None:
    """Review PoC 3(b): the oid of HEAD's changed file, with manifest_hash recomputed."""
    repo = _built(make_repo, git, tmp_path, capsys)
    commit_files(repo, {ROUTES_PATH: ROUTES.replace("return row", "return None")}, "code change")
    assert _changes(repo, capsys)["changed_files"] == [{"status": "M", "path": ROUTES_PATH}]
    _forge(repo, git, ROUTES_PATH, git(repo, "rev-parse", f"HEAD:{ROUTES_PATH}").strip())
    commit_files(repo, {}, "forge")
    assert build.is_our_explorer(repo / "explorer")  # the forgery is internally consistent
    assert main(["changes", "--repo", str(repo)]) == 2
    err = capsys.readouterr().err
    assert "does not match the tree of source_commit" in err and ROUTES_PATH in err


def test_a_source_commit_naming_a_non_commit_object_is_refused(make_repo, git) -> None:
    """Round-2 review: a blob id as source_commit must not read as "commit gone"."""
    repo = make_repo({"a.py": "x = 1\n"})
    since = _head(git, repo)
    manifest = record_manifest(repo, since)
    blob = git(repo, "rev-parse", "HEAD:a.py").strip()
    tree = git(repo, "rev-parse", "HEAD^{tree}").strip()
    for oid, kind in ((blob, "blob"), (tree, "tree")):
        manifest["source_commit"] = oid
        with pytest.raises(ValueError, match=f"names a {kind}, not a commit"):
            compute_changes(repo, {"source_commit": oid}, {"modules": []}, manifest)


def test_a_manifest_listing_a_path_its_commit_lacks_is_refused(make_repo, git) -> None:
    repo = make_repo({"a.py": "x = 1\n"})
    since = _head(git, repo)
    manifest = record_manifest(repo, since)
    manifest["entries"].append({"path": "b.py", "mode": "100644", "oid": "e" * 40})
    with pytest.raises(ValueError, match="does not match the tree of source_commit"):
        compute_changes(repo, {"source_commit": since}, {"modules": []}, manifest)
    manifest["entries"] = []
    with pytest.raises(ValueError, match="does not match the tree of source_commit"):
        compute_changes(repo, {"source_commit": since}, {"modules": []}, manifest)


def test_remap_refuses_a_manifest_its_commit_contradicts(make_repo, git) -> None:
    repo = make_repo({ROUTES_PATH: ROUTES})
    head = _head(git, repo)
    manifest = record_manifest(repo, head)
    manifest["entries"][0]["oid"] = "e" * 40
    with pytest.raises(RemapError, match="does not match the tree of source_commit"):
        remap_model(_model(head), repo, "HEAD", manifest)


def test_after_the_squash_the_manifest_alone_is_the_base(squashed, git, capsys) -> None:
    """With the commit gone there is nothing to compare against, and the manifest path runs."""
    clone, docs_sha, _ = squashed
    assert not _present(clone, git, docs_sha)
    assert _changes(clone, capsys)["anchor"] == "manifest"


@pytest.mark.parametrize("crlf", [False, True])
def test_load_manifest_reads_and_parses_once(tmp_path, monkeypatch, crlf: bool) -> None:
    data, state = _data_dir(tmp_path, _valid())
    path = data / MANIFEST_FILE
    if crlf:  # the canonical-hash fallback: still one read and one parse
        path.write_bytes(path.read_bytes().replace(b"\n", b"\r\n"))
    reads: list[Path] = []
    parses: list[str] = []
    real_read, real_parse = Path.read_bytes, manifest_mod.parse_manifest

    def counting_read(self: Path) -> bytes:
        reads.append(self)
        return real_read(self)

    def counting_parse(raw: bytes, where: str) -> dict[str, Any]:
        parses.append(where)
        return real_parse(raw, where)

    monkeypatch.setattr(Path, "read_bytes", counting_read)
    monkeypatch.setattr(manifest_mod, "parse_manifest", counting_parse)
    assert load_manifest(data, state) == _valid()
    assert reads == [path] and len(parses) == 1


def test_load_manifest_refuses_an_unparseable_file_that_does_not_match(tmp_path) -> None:
    data, state = _data_dir(tmp_path, _valid())
    (data / MANIFEST_FILE).write_bytes(b"{not json")
    with pytest.raises(ValueError, match="missing or does not match"):
        load_manifest(data, state)
    (data / MANIFEST_FILE).unlink()
    (data / MANIFEST_FILE).symlink_to(tmp_path)
    with pytest.raises(ValueError, match="missing or does not match"):
        load_manifest(data, state)
