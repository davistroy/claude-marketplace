"""Find what changed since the docs were built, for --update runs.

Input: state.json (the commit the docs describe), model.json (module paths) and, when the build
wrote one, manifest.json (the path, mode and blob id of every file at that commit). Output:
which modules need fresh analysis. A file edited only in its comments does not count (the
verifier proves this), and documentation files and the explorer itself are ignored.

Two things are compared here and they must describe the same files. The list of changed paths
comes from commits (``source_commit..HEAD``), while the comment-only proof reads the working
tree (``verify.verify_file``). A working tree that differs from HEAD would let the proof pass a
file whose committed code changed, so a dirty tree is refused rather than guessed at.

Paths are relative to the top level of the work tree, the same root ``inventory`` lists and the
model's module paths use, so ``repo`` must be that top level.

Git may be told to hide changes from both reads: a submodule can be ignored (``.gitmodules``,
``diff.ignoreSubmodules``, ``status.ignoreSubmodules``), and a file can be flagged
``assume-unchanged`` or ``skip-worktree`` so that ``git status`` never looks at it. Each of those
would let a stale or edited work tree pass for the committed one, so submodules are always
compared (``--ignore-submodules=none``) and a file is trusted for the comment-only proof only
after its work-tree bytes are shown to be HEAD's.

The base is the manifest when there is one, and the commit otherwise. A squash or rebase merge of
the docs branch leaves ``source_commit`` on no branch (a fresh clone never has it), but the
merged tree holds the same blobs, so the manifest still answers: HEAD's tree is compared with it
entry by entry, and the comment-only proof reads the recorded blob by its id. A recorded blob
missing from the object store (the file was changed again before the merge) cannot be proven
comment-only, so the file counts as changed and is listed in ``missing_blobs``. Without a
manifest (an explorer built before manifests) the commit must still be in the history.
"""

from __future__ import annotations

import itertools
import os
import re
import subprocess
from pathlib import Path, PurePosixPath
from typing import Any

from .gitrun import run_git
from .languages import detect
from .manifest import Entry, blob_present, entries_of, require_matches_commit, tree_entries
from .verify import is_exempt, pathspec_chunks, toplevel, verify_blob_ids, verify_file

#: A SHA-1 or SHA-256 object name. ``HEAD`` or a branch would diff a commit against itself (or
#: against a moving target) and report that nothing changed, so only a full hash is accepted.
_FULL_HASH = re.compile(r"[0-9a-f]{40}|[0-9a-f]{64}", re.IGNORECASE)


def _prefix(module_path: str) -> str:
    """A module path as a ``/``-separated prefix; ``""`` for the repo root (``.``)."""
    prefix = PurePosixPath(module_path).as_posix().strip("/")
    return "" if prefix == "." else prefix


def _claim(path: str, prefix: str) -> int:
    """How much of ``path`` a module path claims: its length, 0 for the root, -1 for none."""
    if not prefix:
        return 0 if "/" not in path else -1
    return len(prefix) if path == prefix or path.startswith(prefix + "/") else -1


def _owners(path: str, modules: list[dict[str, Any]]) -> list[str]:
    """Ids of every module that ties for the longest matching path prefix, in the order given."""
    best: list[str] = []
    best_len = -1
    for module in modules:
        length = _claim(path, _prefix(module["path"]))
        if length < 0:
            continue
        if length > best_len:
            best, best_len = [module["id"]], length
        elif length == best_len:
            best.append(module["id"])
    return best


def modules_for(path: str, modules: list[dict[str, Any]]) -> list[str]:
    """The sorted ids of every module that owns ``path``: those with the longest matching prefix.

    More than one module owns a path when they share a path (a module split in two, or the same
    directory spelled ``src`` and ``./src/``). A change there affects all of them, so none may be
    dropped. The root module (path ``.``) owns only top-level files, so a file in a directory no
    module names stays unowned instead of falling to the root. The result is empty then.
    """
    return sorted(set(_owners(path, modules)))


def module_for(path: str, modules: list[dict[str, Any]]) -> str | None:
    """The first module (in list order) that owns ``path``, or None. See ``modules_for``.

    Kept for callers that want one answer; ``compute_changes`` uses ``modules_for`` so that a tie
    marks every module.
    """
    owners = _owners(path, modules)
    return owners[0] if owners else None


def _git(top: Path, *args: str) -> subprocess.CompletedProcess[bytes]:
    # --no-optional-locks: this only reads, so it must not rewrite the index of a repo in use.
    # GIT_LITERAL_PATHSPECS: a path here is a file name, never pathspec magic (":(top)x.py") or a
    # glob ("w[1].py").
    return run_git(top, *args, literal_pathspecs=True, optional_locks=False)


def _git_out(top: Path, *args: str) -> bytes:
    proc = _git(top, *args)
    if proc.returncode != 0:
        why = proc.stderr.decode("utf-8", "replace").strip()
        raise ValueError(f"git {args[0]} failed: {why}")
    return proc.stdout


def _ignored(path: str, top: Path) -> bool:
    """Output the skill writes itself (its explorer files, see ``verify.is_exempt``) and docs."""
    return is_exempt(path, top)


def _text(field: bytes) -> str:
    try:
        return field.decode("utf-8")
    except UnicodeDecodeError:
        # The report is JSON, which cannot carry bytes that are not text; surrogate escapes would
        # crash the writer later.
        raise ValueError(f"changed path is not valid UTF-8: {field!r}") from None


def _parse_name_status(raw: bytes) -> list[tuple[str, str, str]]:
    """Parse ``git diff --name-status -z`` into ``(status letter, old path, new path)``.

    The output is ``STATUS NUL PATH NUL``, with two paths for a rename or copy. NUL is the only
    byte a path cannot contain, so a path with a tab, a newline or a space survives intact; a
    tab-separated parse would split it. For a path that was not renamed, old and new are equal.
    """
    if raw and not raw.endswith(b"\0"):
        raise ValueError("unexpected git diff output: it is cut off before its last NUL")
    fields = [_text(field) for field in raw.split(b"\0")[:-1]]  # [-1] is what follows the last NUL
    records: list[tuple[str, str, str]] = []
    rest = iter(fields)
    for status in rest:
        kind = status[:1]
        want = 2 if kind in ("R", "C") else 1
        paths = list(itertools.islice(rest, want))
        if not kind or len(paths) != want or not all(paths):
            raise ValueError(f"unexpected git diff output near {status!r}")
        records.append((kind, paths[0], paths[-1]))
    return records


def _modules(model: Any) -> list[dict[str, Any]]:
    modules = model.get("modules") if isinstance(model, dict) else None
    if not isinstance(modules, list) or not all(
        isinstance(m, dict) and isinstance(m.get("id"), str) and isinstance(m.get("path"), str)
        for m in modules
    ):
        raise ValueError("model has no usable modules[] (each needs a string id and path)")
    return modules


def _source_commit(state: Any) -> str:
    since = state.get("source_commit") if isinstance(state, dict) else None
    if not isinstance(since, str) or not since:
        raise ValueError("state has no source_commit")
    if not _FULL_HASH.fullmatch(since):
        raise ValueError(f"source_commit {since!r} is not a full commit hash")
    return since.lower()


def work_tree(repo: Path) -> Path:
    """The top level of the git work tree ``repo`` names; ``ValueError`` when it is anything else.

    Public so the command line can check it before it reads any other input.
    """
    top = toplevel(repo)
    if top is None:
        raise ValueError(f"not inside a git work tree: {repo}")
    if not os.path.samefile(top, repo):
        raise ValueError(f"repo must be the top level of its git work tree ({top}), not {repo}")
    return top


def _require_clean(top: Path) -> None:
    # --ignore-submodules=none: "ignore = all" (in .gitmodules or the config) would otherwise hide
    # a submodule whose work tree was edited.
    if _git_out(
        top, "status", "--porcelain", "-z", "--untracked-files=normal", "--ignore-submodules=none"
    ):
        raise ValueError(
            "working tree is not clean: commit or stash local changes first (the comment-only "
            "check reads the working tree, the list of changed files reads commits)"
        )


def require_plain_index_entry(top: Path, path: str) -> None:
    """Refuse a file that git is told not to look at (``assume-unchanged``, ``skip-worktree``).

    ``git status`` reports such a file as clean whatever is on disk. ``git ls-files -v`` shows an
    ordinary tracked file as ``H``; a lowercase tag means assume-unchanged, ``S`` skip-worktree
    (``s``: both). Anything else is refused as well, because it is not what the clean-tree check
    assumed (``index_entry_problem``).
    """
    # GIT_LITERAL_PATHSPECS makes the path match itself and nothing else, so the first record is
    # this file's; the tag is its first byte (empty when git lists nothing for it).
    tag = _git_out(top, "ls-files", "-v", "-z", "--", path)[:1].decode("ascii", "replace")
    why = index_entry_problem(path, tag)
    if why:
        raise ValueError(why)


def index_entry_problem(path: str, tag: str) -> str | None:
    """Why the ``git ls-files -v`` tag ``tag`` of ``path`` makes its work tree untrustworthy.

    None for ``H``, an ordinary tracked file. The one judgment behind
    ``require_plain_index_entry`` and the batched ``index_tags``.
    """
    if tag == "H":
        return None
    flags = []
    if tag.islower():
        flags.append("assume-unchanged")
    if tag.upper() == "S":
        flags.append("skip-worktree")
    what = (
        " and ".join(flags)
        or f"in an unexpected index state (git ls-files -v tag: {tag or 'none'})"
    )
    return (
        f"{path} is {what}: git status cannot see edits to it, so its comment-only check cannot "
        "be trusted. Clear it (git update-index --no-assume-unchanged --no-skip-worktree "
        "<file>, or widen a sparse checkout) and run again"
    )


def index_tags(top: Path, paths: list[str]) -> dict[str, str]:
    """The ``git ls-files -v`` tag ``require_plain_index_entry`` reads for each of ``paths``.

    Batched: one ``ls-files -v -z`` per ``verify.pathspec_chunks`` run of literal pathspecs. Each
    path gets the tag of the first record its pathspec matches, as the one-path call reads it: the
    path itself, or else the first index entry under a directory of that name. A path git lists
    nothing for is absent (``index_entry_problem`` of ``""``). ``ValueError`` when git fails: the
    caller fails every path of the batch (D74).
    """
    tags: dict[str, str] = {}
    for chunk in pathspec_chunks(sorted(set(paths))):
        wanted = set(chunk)
        out = _git_out(top, "ls-files", "-v", "-z", "--", *chunk)
        for record in out.split(b"\0"):
            if not record:
                continue
            tag = record[:1].decode("ascii", "replace")
            parts = record[2:].decode("utf-8", "surrogateescape").split("/")
            for depth in range(len(parts), 0, -1):
                name = "/".join(parts[:depth])
                if name in wanted:
                    tags.setdefault(name, tag)
    return tags


def require_matches_head(top: Path, head: str, path: str) -> None:
    """Refuse a file whose work-tree bytes are not HEAD's blob, whatever ``git status`` says.

    ``git status`` is only as good as the stat cache, flags and filesystem monitor behind it. The
    hash is taken through the same filters as ``git add`` (``--path``: line endings, attributes),
    so a checkout that converts line endings is not mistaken for an edit.
    """
    blob = _git_out(top, "rev-parse", "--verify", f"{head}:{path}").decode("ascii").strip()
    found = _git_out(top, "hash-object", f"--path={path}", "--", str(top / path))
    if found.decode("ascii").strip() != blob:
        raise ValueError(work_tree_differs(path))


def work_tree_differs(path: str) -> str:
    """The refusal of ``require_matches_head`` and its batched form ``work_tree_blob_ids``."""
    return (
        f"{path} differs from HEAD although git status reports a clean tree (a stale "
        "filesystem monitor or stat cache?): its comment-only check would read the wrong "
        "file. Run git update-index --really-refresh, or restore the file, and run again"
    )


def _c_quoted(path: str) -> bytes:
    """``path`` as one C-style quoted line, as ``hash-object --stdin-paths`` unquotes it.

    Every path is quoted, so a name that starts with a quote, holds a newline or ends in a
    carriage return means itself; bytes outside printable ASCII go as octal escapes.
    """
    out = bytearray(b'"')
    for byte in os.fsencode(path):
        if byte in (0x22, 0x5C):
            out += b"\\" + bytes([byte])
        elif byte < 0x20 or byte >= 0x7F:
            out += b"\\%03o" % byte
        else:
            out.append(byte)
    return bytes(out) + b'"\n'


def work_tree_blob_ids(top: Path, paths: list[str]) -> list[str]:
    """The blob id ``git add`` would store for each work-tree file of ``paths``, in order.

    The batched form of ``require_matches_head``'s ``hash-object --path``: one
    ``hash-object --stdin-paths`` at the top level, which runs each file through the filters of
    its own path (line endings, attributes), as ``--path`` does. Each path must be a readable
    regular file (or a link to one); the caller sends anything else through
    ``require_matches_head``, because one file git cannot open ends the whole call.
    ``ValueError`` when git fails or prints a line per path it was not asked for: the caller fails
    every path of the batch (D74). ``GitTimeout`` propagates.
    """
    if not paths:
        return []
    proc = run_git(
        top,
        "hash-object",
        "--stdin-paths",
        input=b"".join(_c_quoted(p) for p in paths),
        literal_pathspecs=True,
        optional_locks=False,
    )
    if proc.returncode != 0:
        why = proc.stderr.decode("utf-8", "replace").strip()
        raise ValueError(f"git hash-object failed: {why}")
    ids = proc.stdout.decode("ascii", "replace").split()
    if len(ids) != len(paths):
        raise ValueError(f"git hash-object printed {len(ids)} ids for {len(paths)} files")
    return ids


def _comment_only(top: Path, head: str, since: str, path: str) -> bool:
    """True when ``path`` is proven to differ from ``since`` in comments only.

    The proof reads the work tree, so the work tree must first be shown to be HEAD's file; a file
    that cannot be shown that way raises ``ValueError`` instead of being guessed at.
    """
    require_plain_index_entry(top, path)
    full = top / path
    if full.is_symlink() or not full.is_file():
        # Not hashable as a file (``hash-object`` would follow the link and hash its target), and
        # never comment-only: a symlink or a submodule directory has no comments.
        return False
    require_matches_head(top, head, path)
    return verify_file(top, path, since).ok


def _require_utf8(path: str) -> str:
    """``path`` unchanged when it is text; a name that is not UTF-8 cannot go into the report."""
    try:
        path.encode("utf-8")
    except UnicodeEncodeError:
        raw = path.encode("utf-8", "surrogateescape")
        raise ValueError(f"changed path is not valid UTF-8: {raw!r}") from None
    return path


def _manifest_records(old: dict[str, Entry], new: dict[str, Entry]) -> list[tuple[str, str, str]]:
    """``(status, path, path)`` for every entry that differs, as ``_parse_name_status`` gives.

    ``A`` added, ``D`` deleted, ``T`` the kind changed (file, symlink, submodule), ``M`` the
    content or the mode changed. A rename is a ``D`` of the old path and an ``A`` of the new one.
    """
    records = []
    for path in sorted(old.keys() | new.keys()):
        before, after = old.get(path), new.get(path)
        if before == after:
            continue
        if before is None:
            kind = "A"
        elif after is None:
            kind = "D"
        else:
            kind = "T" if before.kind != after.kind else "M"
        records.append((kind, _require_utf8(path), path))
    return records


def _recorded_blob_present(top: Path, entry: Entry) -> bool:
    """True when a manifest entry's object can be read here. A submodule's commit lives in the
    submodule, never in this repository, so it counts as present (it is never read)."""
    return entry.kind == "submodule" or blob_present(top, entry.oid)


def _comment_only_blob(top: Path, head: str, path: str, before: Entry, after: Entry) -> bool:
    """``_comment_only`` with the base read from the manifest's blob id instead of a commit.

    The work-tree checks are the same, so ``changes`` refuses the same index states with or
    without a manifest. The proof itself compares the stored blobs (``verify_blob_ids``); the
    caller has already set aside a recorded blob that is not in the object store.
    """
    require_plain_index_entry(top, path)
    full = top / path
    if full.is_symlink() or not full.is_file():
        return False
    require_matches_head(top, head, path)
    return verify_blob_ids(top, path, (before.mode, before.oid), (after.mode, after.oid)).ok


def compute_changes(
    repo: Path,
    state: dict[str, Any],
    model: dict[str, Any],
    manifest: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """Report what changed between the docs' base and HEAD, by module.

    The base is ``manifest`` (``manifest.load_manifest``, already checked against ``state``)
    when given, and ``state["source_commit"]`` otherwise. Returns ``since``, ``head``,
    ``anchor`` (``"manifest"`` or ``"commit"``: which base was compared), ``changed_files``
    (``{"status", "path"}``, the new path for a rename; with a manifest a rename is a delete
    and an add), ``comment_only_files`` (edited, proven comment-only, so not a change),
    ``removed_files``, ``affected_modules``, ``unmapped_files``, ``before_blobs`` (for each
    changed file that existed at the base, by its new path: the blob id it had there, so
    ``git diff <id> HEAD:<path>`` shows the change without the base commit) and
    ``missing_blobs`` (changed files whose recorded blob is not in the object store, so they
    could not be proven comment-only; always empty for a commit base).

    ``affected_modules`` holds every module that owns a changed path. When several modules share
    the longest matching path they all own it, and all are marked. A rename affects the module it
    left and the one it entered. A file that is a document or part of the explorer owns nothing,
    on either side of a rename. A submodule is a path like any other: a moved pointer marks the
    module that owns the submodule's path.

    ``unmapped_files`` is every changed file that no module path claims, new or modified (a
    renamed file by its new path). It is not limited to new files: an edited file in a directory
    the model never covered is listed here, and the caller must decide what to do with it. A
    deleted file no module claims is listed only in ``removed_files``.

    Raises ``ValueError`` for input that cannot be answered from: a state without a full
    ``source_commit``, a model without ``modules``, a commit not in this repository, a ``repo``
    that is not the top of a git work tree, a working tree that is not clean (a submodule's
    included), or an edited source file whose work-tree bytes cannot be shown to be HEAD's (it is
    flagged assume-unchanged or skip-worktree, or differs from HEAD although git says it does not).
    With a manifest, the commit need not exist; a manifest for another commit is refused, and so
    is one that differs from the tree of its commit while that commit is still here.
    """
    modules = _modules(model)
    since = _source_commit(state)
    top = work_tree(repo)
    if manifest is not None:
        if manifest.get("source_commit") != since:
            raise ValueError(f"the manifest describes another commit than source_commit {since}")
        require_matches_commit(top, manifest)
        base = entries_of(manifest)
    elif _git(top, "cat-file", "-e", f"{since}^{{commit}}").returncode != 0:
        raise ValueError(f"source_commit {since} is not in this repository's history")
    else:
        base = tree_entries(top, since, build_output=True)
    _require_clean(top)
    head = _git_out(top, "rev-parse", "HEAD").decode("ascii").strip()
    # Every path, the build's own files included: ``_ignored`` (``verify.is_exempt``) drops those
    # only while the explorer is ours, exactly as for a commit base. A manifest never lists them,
    # so with a foreign explorer they show as added: reported, never silently dropped.
    current = tree_entries(top, head, build_output=True)
    if manifest is not None:
        records = _manifest_records(base, current)
    else:
        diff = _git_out(
            top, "diff", "--name-status", "-z", "-M", "--ignore-submodules=none", since, head, "--"
        )
        records = _parse_name_status(diff)
    changed: list[dict[str, str]] = []
    comment_only: list[str] = []
    removed: list[str] = []
    unmapped: set[str] = set()
    affected: set[str] = set()
    before_blobs: dict[str, str] = {}
    missing: list[str] = []
    for kind, old, new in records:
        if _ignored(old, top) and _ignored(new, top):
            continue
        if kind != "A" and old in base and new in current:
            before_blobs[new] = base[old].oid
            if manifest is not None and not _recorded_blob_present(top, base[old]):
                missing.append(new)
        if kind == "M" and detect(new) is not None and new not in missing:
            if manifest is None:
                proven = _comment_only(top, head, since, new)
            else:
                proven = _comment_only_blob(top, head, new, base[old], current[new])
            if proven:
                before_blobs.pop(new, None)
                comment_only.append(new)
                continue
        changed.append({"status": kind, "path": new})
        if kind == "D":
            removed.append(old)
        for path in {old, new}:
            if _ignored(path, top):
                continue
            owners = modules_for(path, modules)
            affected.update(owners)
            if not owners and path == new and kind != "D":
                unmapped.add(path)
    return {
        "since": since,
        "head": head,
        "anchor": "commit" if manifest is None else "manifest",
        "changed_files": sorted(changed, key=lambda c: (c["path"], c["status"])),
        "comment_only_files": sorted(comment_only),
        "removed_files": sorted(removed),
        "affected_modules": sorted(affected),
        "unmapped_files": sorted(unmapped),
        "before_blobs": dict(sorted(before_blobs.items())),
        "missing_blobs": sorted(missing),
    }
