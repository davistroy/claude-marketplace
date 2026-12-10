"""Prove that an edited file changed only in its comments.

The skill promises never to change behaviour. This module is the proof. For
each file it compares the version at a base git ref with the working tree:

- python-ast: parse both, drop docstrings, compare the syntax trees.
- ts-printer: (JS/TS) re-print both with comments removed via the
  TypeScript compiler and compare the text. The file is parsed as its extension says
  (``.ts``/``.mts``/``.cts`` TypeScript, ``.tsx`` TSX, ``.js``/``.mjs``/``.cjs`` JavaScript,
  ``.jsx`` JSX; see ts_print.js). A parse error in either version fails the file, because
  TypeScript skips the tokens it cannot parse. Layout a comment changes without changing
  the code is normalised first (empty blocks, JSX children the compiler discards). The
  compiler is found from explicit candidates only (``ts_search_paths``), must be the pinned
  ``TS_VERSION`` with a known ``lib/typescript.js`` hash, and its version and location are
  recorded in the passing result. There is no fallback: without
  node and typescript a JS/TS file fails, because no line-based check can
  tell a comment from text inside a template literal, regex or JSX.
- comment-lines: (everything else) a line diff may only INSERT lines, and
  every inserted line must be blank or a comment in that language.

Before any method, git must report no mode change against the base (``_mode_guard``): neither
``git diff --raw`` (work tree) nor ``git diff --cached --raw`` (index) may show one, so git's
own ``core.fileMode`` rule decides what counts, and neither side may be a symlink. A new
executable bit changes behaviour without changing one line. Before that, no attribute source
outside the commit may apply (``attribute_source_problem``): attributes decide line-ending
conversion and filters, so an uncommitted one would decide what is judged.

After a method passes, ``guards.common_guards`` runs for every method (directives, line
endings, protected headers, continuations). comment-lines also runs ``guards.context_guard``
(no new line inside a heredoc, string, block scalar and so on). See guards.py for each rule and
why it exists.

A file that fails is reverted by the skill. This check is deliberately strict:
a false failure costs one reverted file; a false pass could ship a bug.

Every git call goes through ``gitrun.run_git``, so it has a timeout (``gitrun.READ_TIMEOUT``).
A git that outlives it raises ``GitTimeout`` (a ``GitError``) out of every helper here, never a
``None`` or an empty result: a killed git proves nothing, so no file is judged from it (D74).
The helpers that return ``None`` say in their docstrings what ``None`` means; where ``None``
would let a check pass (``_base_mode``), a git failure raises ``GitError`` instead.

Size caps (``limits``, plan v15 item 6.4). A file over its byte cap (``MAX_BYTES``,
``MAX_PYTHON_BYTES`` for python-ast) fails with ``TOO_LARGE`` before its content is read: the
size of each stored side comes from git (``ls-tree -l`` for a path at a ref, which the mode check
runs anyway; ``cat-file --batch-check`` for a blob named by id) and the work-tree size from
``os.lstat``, and the work-tree read itself stops one byte past the cap. A text that comes out of
git longer than the cap anyway (a checkout filter grew it) fails too. Then, before difflib runs,
a diff with more than ``MAX_DIFF_LINES`` lines or ``MAX_DIFF_PAIRS`` pairs of equal lines fails
the same way. There is no fallback, as ``traps`` has: the proof is difflib's opcodes. Within the
caps every verdict is the one the verifier gave before the caps existed. Each judgment builds its
line diff once (``guards.LineDiff``) and hands it to every consumer.
"""

from __future__ import annotations

import ast
import functools
import json
import os
import re
import shutil
import stat
import subprocess
import tempfile
from collections.abc import Collection, Iterable, Iterator, Mapping
from dataclasses import asdict, dataclass
from pathlib import Path
from typing import Any, NamedTuple

from .gitrun import GitError, GitTimeout, run_git, stream_git
from .guards import LineDiff, common_guards, context_guard
from .inventory import OUTPUT_DIR, is_migration
from .languages import Lang, detect
from .limits import (
    MAX_BYTES,
    MAX_DIFF_LINES,
    MAX_DIFF_PAIRS,
    MAX_PYTHON_BYTES,
    TOO_LARGE,
    byte_limit,
    matching_pairs,
)


@dataclass
class Result:
    path: str
    method: str
    ok: bool
    detail: str = ""

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


def toplevel(repo: Path) -> Path | None:
    """The work-tree root that contains ``repo``, or None when ``repo`` is not in a work tree.

    Every path the verifier reads or reports is relative to this root, so ``--repo`` may name any
    directory inside the repository.

    None: ``git rev-parse --show-toplevel`` exited non-zero (not a work tree, a bare repository,
    or git failed). Every caller refuses on None (a failing ``Result`` or ``NotADirectoryError``),
    so it never lets a file pass. ``GitTimeout`` propagates: a killed git is not "not a work
    tree".
    """
    proc = run_git(repo, "rev-parse", "--show-toplevel")
    if proc.returncode != 0:
        return None
    return Path(proc.stdout.decode("utf-8", "surrogateescape").strip())


def git_show(repo: Path, ref: str, rel: str) -> str | None:
    """Return ``rel`` as checkout at ``ref`` would write it, or None if it was not there.

    ``cat-file --filters`` applies the same eol/autocrlf conversion as a checkout, so a CRLF work
    tree from ``core.autocrlf`` compares equal, while a real line-ending change does not.

    None: git could not read the object (``rel`` absent at ``ref``, a bad ref, or any other
    ``cat-file`` failure) or its bytes are not UTF-8. ``verify_file`` fails the file on None;
    ``remap`` treats it as "no text at that commit" and ``traps`` as "no base", neither of which
    passes a file. ``GitTimeout`` propagates and is never None.
    """
    proc = run_git(repo, "cat-file", "--filters", f"{ref}:{rel}")
    if proc.returncode != 0:
        return None
    try:
        return proc.stdout.decode("utf-8")
    except UnicodeDecodeError:
        return None


def git_blob(repo: Path, ref: str, rel: str) -> str | None:
    """Return ``rel`` at ``ref`` exactly as git stores it (no filters), or None if it was not there.

    What a commit changed is the difference between two stored blobs. Read through
    ``--filters``, both sides would be converted by whatever attributes the work tree holds
    today, which need not be the commit's (review fix 1): an untracked ``* text eol=crlf`` turns a
    committed LF -> CRLF change into two equal CRLF texts.

    None: git could not read the blob (``rel`` absent at ``ref``, a bad ref, or any other
    ``cat-file`` failure) or its bytes are not UTF-8. ``verify_blobs``, the only caller, fails
    the file on None. ``GitTimeout`` propagates and is never None.
    """
    proc = run_git(repo, "cat-file", "blob", f"{ref}:{rel}")
    if proc.returncode != 0:
        return None
    try:
        return proc.stdout.decode("utf-8")
    except UnicodeDecodeError:
        return None


#: Bytes read from a streamed git listing at a time.
_READ_CHUNK = 1 << 16


class TreeBlob(NamedTuple):
    """One blob entry of a tree: its git mode, its object id and its size in bytes."""

    mode: str
    oid: str
    size: int


def tree_blobs(top: Path, ref: str, wanted: Collection[str]) -> dict[str, TreeBlob]:
    """``{path: (mode, object id, size)}`` for each path of ``wanted`` that ``ref`` holds as a blob.

    The batched form of ``git_blob``'s lookup and ``_base_entry``: one streamed
    ``ls-tree -r -z --full-tree --long`` reads the whole tree, and only the wanted paths are kept,
    so memory follows ``wanted``, not the tree. A path that is absent, a directory or a submodule
    (a ``commit`` entry) is left out; ``git_blob`` reads none of those either. The size is what
    lets ``verify_blob_batch`` refuse an over-cap blob without reading it.

    ``GitError`` when git exits non-zero or prints a record this does not understand, a listing
    cut off before its last NUL included: a partial listing would read as "absent". The caller
    fails every path of the batch on it (D74). ``GitTimeout`` propagates.
    """
    found: dict[str, TreeBlob] = {}

    def take(record: bytes) -> None:
        head, tab, name = record.partition(b"\t")
        fields = head.split()  # --long pads the size with spaces
        if not tab or not name or len(fields) != 4:
            raise GitError(f"unexpected git ls-tree output: {record[:200]!r}", "ls-tree")
        path = name.decode("utf-8", "surrogateescape")
        if fields[1] == b"blob" and path in wanted:
            if not fields[3].isdigit():
                raise GitError(f"unexpected git ls-tree output: {record[:200]!r}", "ls-tree")
            mode, oid = fields[0].decode("ascii", "replace"), fields[2].decode("ascii")
            found[path] = TreeBlob(mode, oid, int(fields[3]))

    with stream_git(top, "ls-tree", "-r", "-z", "--full-tree", "--long", ref) as git:
        tail = b""
        while chunk := git.stdout.read(_READ_CHUNK):
            *whole, tail = (tail + chunk).split(b"\0")
            for record in whole:
                take(record)
        if tail:
            raise GitError("unexpected git ls-tree output: cut off before its last NUL", "ls-tree")
    if git.returncode != 0:
        why = git.stderr.decode("utf-8", "replace").strip()
        raise GitError(f"git ls-tree failed for {ref}: {why}", "ls-tree")
    return found


def read_blobs(top: Path, oids: Iterable[str]) -> dict[str, str | None]:
    """The stored bytes of each blob in ``oids`` as UTF-8 text, through one ``cat-file --batch``.

    The batched form of ``git_blob``: no filters, so each text is the blob exactly as git stores
    it. None for an object git reports ``missing``, one that is not a blob, or bytes that are not
    UTF-8: the cases where ``git_blob`` returns None, which the caller fails the file on.

    ``GitError`` when git exits non-zero or its output is not one record per object asked for, in
    order: the caller fails every path of the batch (D74). ``GitTimeout`` propagates.
    """
    asked = list(dict.fromkeys(oids))
    if not asked:
        return {}
    proc = run_git(top, "cat-file", "--batch", input="".join(f"{o}\n" for o in asked).encode())
    if proc.returncode != 0:
        why = proc.stderr.decode("utf-8", "replace").strip()
        raise GitError(
            f"git cat-file --batch failed with exit {proc.returncode}: {why}", "cat-file"
        )
    out, pos = proc.stdout, 0
    texts: dict[str, str | None] = {}
    for oid in asked:
        end = out.find(b"\n", pos)
        header = out[pos:end].decode("ascii", "replace").split(" ") if end >= 0 else []
        if not header or header[0] != oid:
            raise GitError(f"unexpected git cat-file --batch output for {oid}", "cat-file")
        pos = end + 1
        if header[1:] == ["missing"]:
            texts[oid] = None
            continue
        if len(header) != 3 or not header[2].isdigit():
            raise GitError(f"unexpected git cat-file --batch header for {oid}", "cat-file")
        size = int(header[2])
        data = out[pos : pos + size]
        if len(data) != size or out[pos + size : pos + size + 1] != b"\n":
            raise GitError(f"git cat-file --batch output for {oid} is cut off", "cat-file")
        pos += size + 1
        try:
            texts[oid] = data.decode("utf-8") if header[1] == "blob" else None
        except UnicodeDecodeError:
            texts[oid] = None
    if pos != len(out):
        raise GitError("unexpected git cat-file --batch output after the last object", "cat-file")
    return texts


def blob_sizes(top: Path, oids: list[str]) -> list[int | None]:
    """The size in bytes of each blob in ``oids``, in order, through one ``cat-file --batch-check``.

    None for an object that is missing or not a blob, and for every object when git fails or
    answers in a shape this does not understand. A None size never passes a file: the caller then
    reads the blob as before, and a blob git cannot read fails, while one it can read is held to
    the cap by its length (``_judge``). ``GitTimeout`` propagates.
    """
    if not oids:
        return []
    asked = "".join(f"{o}\n" for o in oids).encode()
    proc = run_git(top, "cat-file", "--batch-check", input=asked)
    lines = proc.stdout.decode("ascii", "replace").splitlines()
    if proc.returncode != 0 or len(lines) != len(oids):
        return [None] * len(oids)
    sizes: list[int | None] = []
    for line in lines:
        fields = line.split(" ")
        ok = len(fields) == 3 and fields[1] == "blob" and fields[2].isdigit()
        sizes.append(int(fields[2]) if ok else None)
    return sizes


#: The name git reads per-directory attributes from. Compared case-insensitively: on a
#: case-insensitive file system ``.GitAttributes`` is opened as ``.gitattributes``.
GITATTRIBUTES = ".gitattributes"

#: Pathspec for every ``.gitattributes`` in the repository, in any case.
_ATTR_PATHSPEC = ":(glob,icase)**/.gitattributes"

#: Directories git falls back to for the system attributes file when ``git var`` cannot say.
_SYSTEM_ATTR_FALLBACK = ("/etc/gitattributes", "/usr/local/etc/gitattributes")


def _git_plain(top: Path, *args: str) -> subprocess.CompletedProcess[bytes]:
    """Run git with pathspec magic on, whatever the caller's environment says.

    Any exit code is returned for the caller to judge; ``GitTimeout`` propagates.
    """
    return run_git(top, *args, strip_pathspec_env=True)


def _has_rules(path: Path) -> bool:
    """True when the attributes file ``path`` holds any line that is not blank or a comment.

    A file that exists but cannot be read counts as holding rules (fail closed). Read a line at a
    time, so a huge file costs one line of memory.
    """
    try:
        with open(path, encoding="utf-8", errors="replace") as fh:
            return any(line.strip() and not line.lstrip().startswith("#") for line in fh)
    except FileNotFoundError:
        return False
    except OSError:
        return path.exists()


def _outside_attr_files(top: Path) -> list[Path] | None:
    """The attribute files git reads that no commit holds: info, per-user and system-wide.

    None when git cannot say where the repository's ``info/attributes`` is (fail closed).
    """
    proc = _git_plain(top, "rev-parse", "--git-path", "info/attributes")
    if proc.returncode != 0:
        return None
    info = Path(os.fsdecode(proc.stdout.strip()))
    files = [info if info.is_absolute() else top / info]
    for var in ("GIT_ATTR_GLOBAL", "GIT_ATTR_SYSTEM"):
        proc = _git_plain(top, "var", var)
        if proc.returncode == 0 and proc.stdout.strip():
            files.append(Path(os.fsdecode(proc.stdout.strip())))
        elif proc.returncode != 0 and var == "GIT_ATTR_GLOBAL":
            # Older git (< 2.42) has no ``git var GIT_ATTR_*``: derive the per-user file.
            conf = _git_plain(top, "config", "--path", "--get", "core.attributesFile")
            if conf.returncode == 0 and conf.stdout.strip():
                files.append(Path(os.fsdecode(conf.stdout.strip())).expanduser())
            xdg = os.environ.get("XDG_CONFIG_HOME") or os.path.expanduser("~/.config")
            files.append(Path(xdg, "git", "attributes"))
        elif proc.returncode != 0 and not os.environ.get("GIT_ATTR_NOSYSTEM"):
            files.extend(Path(p) for p in _SYSTEM_ATTR_FALLBACK)
    return files


#: The most bytes of pathspec one batched git call takes. Windows caps a whole command line at
#: 32,767 characters, so the ``.gitattributes`` paths of a large batch go in several calls.
_PATHSPEC_CHUNK = 8000


def pathspec_chunks(names: list[str]) -> Iterator[list[str]]:
    """``names`` in runs whose total length stays under ``_PATHSPEC_CHUNK`` (one name per run at
    least, whatever its length)."""
    run: list[str] = []
    size = 0
    for name in names:
        if run and size + len(name) + 1 > _PATHSPEC_CHUNK:
            yield run
            run, size = [], 0
        run.append(name)
        size += len(name) + 1
    if run:
        yield run


def _attr_files_problem(top: Path, names: Iterable[str]) -> str | None:
    """Why some ``.gitattributes`` in ``names`` is not exactly HEAD's, or None when none is.

    Each must be tracked, carry no ``assume-unchanged`` / ``skip-worktree`` flag, and match HEAD
    in both the index and the work tree. A file in neither the index nor the work tree is fine.
    The first problem in sorted order is reported.

    Batched: one ``ls-files -v -z`` over every name, then one ``diff --name-only -z HEAD`` and one
    ``diff --name-only -z --cached HEAD`` over the tracked ones (per ``_PATHSPEC_CHUNK`` run of
    paths), all with literal pathspecs. A git that fails fails the whole batch, never one name:
    an empty listing from a failed git is not "untracked" and an empty diff is not "unchanged"
    (D74). Only the index entry with exactly the name counts, as a literal pathspec would also
    match the files under a directory of that name.
    """
    ordered = sorted(set(names))
    tags: dict[bytes, set[bytes]] = {}
    for chunk in pathspec_chunks(ordered):
        listed = _git_plain(top, "--literal-pathspecs", "ls-files", "-v", "-z", "--", *chunk)
        if listed.returncode != 0:
            return f"git ls-files failed for {', '.join(chunk)}"
        for entry in listed.stdout.split(b"\0"):
            if entry:
                # ``<tag> <path>``: an unmerged path is listed once per stage.
                tags.setdefault(entry[2:], set()).add(entry[:1])
    tracked = sorted(os.fsdecode(p) for p in tags)
    differs: set[bytes] = set()
    for chunk in pathspec_chunks(tracked):
        for extra in ((), ("--cached",)):
            proc = _git_plain(
                top,
                "--literal-pathspecs",
                "diff",
                "--name-only",
                "-z",
                *extra,
                "HEAD",
                "--",
                *chunk,
            )
            if proc.returncode != 0:
                return f"git diff failed for {', '.join(chunk)}"
            differs.update(p for p in proc.stdout.split(b"\0") if p)
    for name in ordered:
        key = os.fsencode(name)
        found = tags.get(key)
        if not found:
            if os.path.lexists(top / name):
                return f"{name} is not tracked"
            continue
        if b"M" in found:
            return f"{name} is unmerged"
        if found != {b"H"}:
            return f"{name} is flagged assume-unchanged or skip-worktree"
        if key in differs:
            return f"{name} differs from HEAD"
    return None


def attribute_source_problem(top: Path, rel: str | Iterable[str] | None = None) -> str | None:
    """Refuse when attributes that no commit holds could decide how a file is read (review fix 1).

    Attributes pick line-ending conversion and filters, so they decide what ``git_show``,
    ``git add`` and ``hash-object --path`` see. Only attributes committed at HEAD and unchanged
    are trusted. Refused: a ``.git/info/attributes``, per-user (``core.attributesFile``) or
    system attributes file with any rule; ``attr.tree`` or ``GIT_ATTR_SOURCE`` (attributes read
    from another tree); and a ``.gitattributes`` (any case) that is untracked, ignored, flagged
    ``assume-unchanged`` / ``skip-worktree`` or differs from HEAD. With ``rel`` (one path or
    several) only the directories that hold those paths are looked at: git reads a
    ``.gitattributes`` only for paths at or below its own directory, so one inside an ignored
    ``node_modules/pkg/`` cannot change how a judged file is read. Without ``rel``, the whole
    repository, ignored directories included.

    One call checks a whole batch at a fixed cost: the four calls that find the attribute files
    outside any commit, then the batched ``_attr_files_problem`` over every candidate
    ``.gitattributes`` of every path. A problem anywhere in the batch is the answer for every
    path in it; a caller that hands the result on (``attrs_checked`` of ``verify_file``,
    ``verify_blobs`` and ``verify_blob_ids``) fails every path of the batch on a problem. Nothing
    is cached between calls: the answer is good only for the step that asked.
    """
    outside = _outside_attr_files(top)
    if outside is None:
        return "attributes cannot be checked: git cannot locate info/attributes"
    for path in outside:
        if _has_rules(path):
            return f"attributes outside any commit: {path} sets rules"
    if os.environ.get("GIT_ATTR_SOURCE"):
        return "attributes outside any commit: GIT_ATTR_SOURCE is set"
    if _git_plain(top, "config", "--get", "attr.tree").returncode == 0:
        return "attributes outside any commit: attr.tree is configured"
    names: set[str] = set()
    if rel is None:
        for args in (
            ("ls-files", "-z"),
            ("ls-files", "-z", "--others"),
            ("diff", "--name-only", "-z", "HEAD"),
            ("diff", "--name-only", "-z", "--cached", "HEAD"),
        ):
            proc = _git_plain(top, *args, "--", _ATTR_PATHSPEC)
            if proc.returncode != 0:
                return "attributes cannot be checked: git failed listing .gitattributes files"
            names.update(os.fsdecode(p) for p in proc.stdout.split(b"\0") if p)
    else:
        dirs: set[str] = set()
        for one in [rel] if isinstance(rel, str) else rel:
            parts = Path(one).parts[:-1]
            dirs.update("/".join(parts[:depth]) for depth in range(len(parts) + 1))
        for here in sorted(dirs):
            names.add(f"{here}/{GITATTRIBUTES}" if here else GITATTRIBUTES)
            try:
                entries = os.listdir(top / here)
            except OSError:
                continue
            names.update(
                f"{here}/{e}" if here else e for e in entries if e.lower() == GITATTRIBUTES
            )
    why = _attr_files_problem(top, names)
    if why:
        return (
            f"attributes outside any commit: {why}, so line endings and filters would not "
            "be the commit's. Commit, restore or remove it and run again"
        )
    return None


def git_size(repo: Path, ref: str, rel: str) -> int | None:
    """The size in bytes of ``rel`` at ``ref`` as git stores it, or None if it was not there.

    Cheap: git reads the object header, not the file. ``git_show`` after it reads the whole file.

    None: ``cat-file -s`` exited non-zero (``rel`` absent at ``ref``, a bad ref, or any other git
    failure). Its one caller, ``traps``, then reads the base with ``git_show``, which is None for
    the same object, so the base counts as empty and every line as added. ``GitTimeout``
    propagates and is never None.
    """
    proc = run_git(repo, "cat-file", "-s", f"{ref}:{rel}")
    return int(proc.stdout) if proc.returncode == 0 else None


_DocParent = ast.Module | ast.ClassDef | ast.FunctionDef | ast.AsyncFunctionDef
_DOC_PARENTS = (ast.Module, ast.ClassDef, ast.FunctionDef, ast.AsyncFunctionDef)


def _docstring_stmt(node: _DocParent) -> ast.Expr | None:
    """The statement that is ``node``'s docstring, or None. The one definition of a docstring."""
    body = node.body
    if (
        body
        and isinstance(body[0], ast.Expr)
        and isinstance(body[0].value, ast.Constant)
        and isinstance(body[0].value.value, str)
    ):
        return body[0]
    return None


def _strip_docstrings(tree: ast.AST) -> None:
    for node in ast.walk(tree):
        if isinstance(node, _DOC_PARENTS) and _docstring_stmt(node) is not None:
            node.body = node.body[1:] or [ast.Pass()]


def docstring_stmts(tree: ast.AST) -> list[ast.Expr]:
    """Every docstring statement in ``tree``, in tree order (not line order).

    A docstring is what ``_strip_docstrings`` removes, so the two cannot disagree about which
    string statements are comments.
    """
    found = []
    for node in ast.walk(tree):
        stmt = _docstring_stmt(node) if isinstance(node, _DOC_PARENTS) else None
        if stmt is not None:
            found.append(stmt)
    return found


_DOC_OWNERS = (ast.ClassDef, ast.FunctionDef, ast.AsyncFunctionDef)


def _docstrings(tree: ast.AST) -> dict[tuple[str, ...], str]:
    """Docstrings keyed by the chain of class/def names (``name#n`` for the n-th duplicate)."""
    found: dict[tuple[str, ...], str] = {}

    def visit(node: ast.AST, key: tuple[str, ...], seen: dict[str, int]) -> None:
        for child in ast.iter_child_nodes(node):
            if isinstance(child, _DOC_OWNERS):
                n = seen.get(child.name, 0)
                seen[child.name] = n + 1
                child_key = (*key, child.name if n == 0 else f"{child.name}#{n}")
                doc = ast.get_docstring(child, clean=False)
                if doc is not None:
                    found[child_key] = doc
                visit(child, child_key, {})
            else:
                visit(child, key, seen)

    module_doc = ast.get_docstring(tree, clean=False) if isinstance(tree, ast.Module) else None
    if module_doc is not None:
        found[()] = module_doc
    visit(tree, (), {})
    return found


def _docstring_guard(tree_before: ast.AST, tree_after: ast.AST) -> str | None:
    """Existing docstrings are runtime data (PLY, argparse, doctest): they must not change."""
    old, new = _docstrings(tree_before), _docstrings(tree_after)
    for key, doc in old.items():
        if new.get(key) != doc:
            return f"existing docstring changed: {'.'.join(key) or '<module>'}"
    for key, doc in new.items():
        if key not in old and ">>>" in doc:
            return f"new docstring contains a doctest: {'.'.join(key) or '<module>'}"
    return None


def _python(rel: str, before: str, after: str) -> Result:
    # Parse bytes, not str, so a coding cookie is honoured exactly as the real import would.
    try:
        tree_before = ast.parse(before.encode("utf-8"))
    except SyntaxError as exc:
        return Result(rel, "python-ast", False, f"base version does not parse: {exc}")
    try:
        tree_after = ast.parse(after.encode("utf-8"))
    except SyntaxError as exc:
        return Result(rel, "python-ast", False, f"edited version does not parse: {exc}")
    why = _docstring_guard(tree_before, tree_after)
    if why:
        return Result(rel, "python-ast", False, why)
    _strip_docstrings(tree_before)
    _strip_docstrings(tree_after)
    if ast.dump(tree_before) == ast.dump(tree_after):
        return Result(rel, "python-ast", True)
    return Result(
        rel, "python-ast", False, "syntax tree changed (code, not just comments or docstrings)"
    )


def _block_close(text: str, start: str, end: str, depth: int, nested: bool) -> tuple[int, int]:
    """Scan ``text`` inside a block comment at ``depth``.

    Return ``(depth, index just past the close)``; the index is -1 when the line ends still open.
    Without nesting the first ``end`` closes the comment, whatever ``start``s it contains.
    """
    i = 0
    while i < len(text):
        if nested and text.startswith(start, i):
            depth, i = depth + 1, i + len(start)
        elif text.startswith(end, i):
            depth, i = depth - 1, i + len(end)
            if depth == 0:
                return 0, i
        else:
            i += 1
    return depth, -1


#: The ``comment_scan`` key of a line comment. A block comment is numbered from 1 in its chunk.
LINE_COMMENT = 0


def iter_comment_scan(
    lines: Iterable[str], lang: Lang, problems: list[str] | None = None
) -> Iterator[tuple[int, str] | None]:
    """Classify each line of an inserted chunk as blank, a comment, or something else, lazily.

    Yields one item per line. It is None for a blank line or any line that is not comment, else
    ``(key, text)``: ``key`` is ``LINE_COMMENT`` for a line comment, or the number of the block
    comment the line belongs to. ``text`` is what is inside the comment on that line, with the
    opening and closing marker removed and nothing else (``// x`` gives `` x``; a block line
    inside ``/** ... */`` keeps its leading ``*``).

    ``problems``, when given, receives the first reason the chunk is not all blank and comment
    lines, once the scan has read far enough to know it (an unterminated block comment is known at
    the end). Nothing is kept per line, so a reader that handles one item at a time needs memory
    for one.

    For ``lang.nested_block`` languages the block-comment depth is counted, so ``/* a /* b */``
    is still open; a chunk must end at depth 0 with nothing but blanks after the final close.
    This is the one definition of "a comment line" that ``comment_chunk_ok`` and ``traps`` share.
    """
    block: tuple[str, str] | None = None
    depth = 0
    key = LINE_COMMENT
    for raw in lines:
        s = raw.strip()
        if block is None:
            if not s:
                yield None
                continue
            marker = next((m for m in lang.line if s.startswith(m)), None)
            if marker is not None:
                yield (LINE_COMMENT, s[len(marker) :])
                continue
            block = next(((b, e) for b, e in lang.block if s.startswith(b)), None)
            if block is None:
                if problems is not None and not problems:
                    problems.append(f"non-comment line added: {raw!r}")
                yield None
                continue
            s, depth, key = s[len(block[0]) :], 1, key + 1
        depth, close = _block_close(s, block[0], block[1], depth, lang.nested_block)
        if close < 0:
            yield (key, s)
            continue
        if s[close:].strip() and problems is not None and not problems:
            problems.append(f"code after block-comment end: {raw!r}")
        yield (key, s[: close - len(block[1])])
        block = None
    if block is not None and problems is not None and not problems:
        problems.append("unterminated block comment in inserted lines")


def comment_scan(lines: list[str], lang: Lang) -> tuple[list[tuple[int, str] | None], str]:
    """``iter_comment_scan`` as a list and the first reason the chunk is not all comment, or "".

    Returns ``(found, why)``. ``found[i]`` is the item for ``lines[i]``.
    """
    problems: list[str] = []
    found = list(iter_comment_scan(lines, lang, problems))
    return found, problems[0] if problems else ""


def comment_chunk_ok(lines: list[str], lang: Lang) -> tuple[bool, str]:
    """True when every line in an inserted chunk is blank or a comment (see ``comment_scan``)."""
    why = comment_scan(lines, lang)[1]
    return not why, why


def _comment_lines(
    rel: str, before: str, after: str, lang: Lang, diff: LineDiff | None = None
) -> Result:
    diff = diff or LineDiff.of(before, after)
    b = diff.b
    for tag, i1, i2, j1, j2 in diff.opcodes:
        if tag == "equal":
            continue
        if tag != "insert":
            return Result(rel, "comment-lines", False, f"{tag} of base lines {i1 + 1}-{i2}")
        ok, why = comment_chunk_ok(b[j1:j2], lang)
        if not ok:
            return Result(rel, "comment-lines", False, f"{why} (edited lines {j1 + 1}-{j2})")
    return Result(rel, "comment-lines", True)


TS_SCRIPT = Path(__file__).with_name("ts_print.js")

#: The one TypeScript compiler the printer trusts (SEC-01): its ``package.json`` must say name
#: ``typescript`` and this version, and ``lib/typescript.js`` must hash to ``TS_SHA256``. npm
#: tarballs are deterministic, so every install of 5.6.3 holds these bytes. Mirrored in
#: ``ts_print.js``, which checks them before running any of the package; a test keeps the two
#: in step.
TS_VERSION = "5.6.3"
TS_SHA256 = "f316520790d4db220a10d890c5f85310e26a1bd3c104b8d3b5eb62ba0491651b"

#: Set to exactly ``1`` to let the printer also look in the target repo's own directories.
TS_ALLOW_REPO_ENV = "DOCUMENT_REPO_TS_ALLOW_REPO"

#: Seconds one printer run may take, and the V8 heap (MB) it may use. A run that exceeds either
#: fails the file instead of hanging or growing past the per-process memory ceiling.
TS_TIMEOUT = 120
TS_HEAP_MB = 1024

#: ``ts_print.js`` exit codes besides 0: it ran but could not print, and no typescript package.
_TS_NOT_FOUND = 3
_TS_TIMED_OUT = 124


def node_binary() -> str | None:
    return shutil.which("node")


def _neutral_dir() -> str:
    """A directory to run ``npm`` in that belongs to neither the target repo nor the caller's cwd.

    The user's home, or the tool's own directory when there is no home. ``npm`` reads the
    ``.npmrc`` of the project around its cwd, and the CLI is usually started inside the repo
    being verified, so the repo's configuration must not decide where the global root is.
    """
    home = os.path.expanduser("~")
    return home if os.path.isdir(home) else str(Path(__file__).parent)


@functools.lru_cache(maxsize=1)
def _npm_global_root() -> str | None:
    npm = shutil.which("npm")
    if npm is None:
        return None
    try:
        proc = subprocess.run(
            [npm, "root", "-g"],
            capture_output=True,
            text=True,
            errors="replace",
            timeout=30,
            cwd=_neutral_dir(),
        )
    except (OSError, subprocess.TimeoutExpired):
        return None
    if proc.returncode != 0:
        return None
    return proc.stdout.strip() or None


def _dirs_up_to(start: Path, root: Path) -> list[Path]:
    """``start`` and its parents up to and including ``root``; empty if ``start`` is outside."""
    chain = [start, *start.parents]
    return chain[: chain.index(root) + 1] if root in chain else []


def ts_search_paths(repo: Path, rel: str | None = None) -> list[str]:
    """Candidate locations for the typescript package, in the order ``ts_print.js`` tries them.

    ``ts_print.js`` loads the first candidate that holds the pinned compiler (name
    ``typescript``, version ``TS_VERSION``, ``lib/typescript.js`` hashing to ``TS_SHA256``) and
    skips, without running, any candidate holding something else. It never walks up from a
    candidate. A candidate is a project directory (it holds ``node_modules/typescript``), a
    ``node_modules`` directory, or the package directory itself. In order:

    1. each entry of ``DOCUMENT_REPO_TS_PATHS`` (an ``os.pathsep``-separated list).
    2. the npm global root, asked from a neutral directory so a repo ``.npmrc`` cannot steer it.
    3. only when ``DOCUMENT_REPO_TS_ALLOW_REPO=1``: every directory from the one holding
       ``repo / rel`` up to and including ``repo``, nearest first. Never above ``repo``; a
       ``rel`` that leaves the work tree contributes nothing. Without ``rel`` this is just
       ``repo``. The target's own directories come last and only on request because whatever
       they hold is the code being judged (SEC-01): a ``typescript`` there is untrusted even
       when it passes the pin, so it never outranks a tool-owned one.

    A directory that repeats an earlier one is dropped, keeping its first place.
    """
    ordered: list[str] = []
    extra = os.environ.get("DOCUMENT_REPO_TS_PATHS")
    if extra:
        ordered.extend(p for p in extra.split(os.pathsep) if p)
    global_root = _npm_global_root()
    if global_root:
        ordered.append(global_root)
    if os.environ.get(TS_ALLOW_REPO_ENV) == "1":
        root = Path(os.path.normpath(repo))
        local = [str(root)]
        if rel is not None:
            own = Path(os.path.normpath(root / rel)).parent
            local = [str(d) for d in _dirs_up_to(own, root)] or local
        ordered.extend(local)
    seen: set[str] = set()
    unique: list[str] = []
    for candidate in ordered:
        key = os.path.normcase(os.path.normpath(candidate))
        if key not in seen:
            seen.add(key)
            unique.append(candidate)
    return unique


def _run_printer(
    repo: Path, rel: str, before: str, after: str
) -> subprocess.CompletedProcess[str] | None:
    """Run ``ts_print.js`` on both texts. None means there is no ``node`` to run it with.

    ``rel`` is only a name: its extension picks the script kind. The texts go through files as
    bytes, so every ``\\r`` reaches TypeScript untouched (``write_text`` would turn each ``\\n``
    into ``\\r\\n`` on Windows).
    """
    node = node_binary()
    if node is None:
        return None
    with tempfile.TemporaryDirectory() as tmp:
        a, b = Path(tmp, "before"), Path(tmp, "after")
        a.write_bytes(before.encode("utf-8"))
        b.write_bytes(after.encode("utf-8"))
        cmd = [
            node,
            f"--max-old-space-size={TS_HEAP_MB}",
            str(TS_SCRIPT),
            json.dumps(ts_search_paths(repo, rel)),
            str(a),
            str(b),
            rel,
        ]
        try:
            return subprocess.run(
                cmd, capture_output=True, text=True, errors="replace", timeout=TS_TIMEOUT
            )
        except subprocess.TimeoutExpired:
            return subprocess.CompletedProcess(
                cmd, _TS_TIMED_OUT, "", f"timed out after {TS_TIMEOUT}s"
            )


def typescript_available(repo: Path) -> bool:
    proc = _run_printer(repo, "probe.ts", "", "")
    return proc is not None and proc.returncode == 0


def _printer_verdict(stdout: str) -> tuple[bool, int, int, str, str] | None:
    """Parse ``ts_print.js`` output into ``(equal, before_errors, after_errors, version, where)``.

    None when any of the five is missing or of the wrong type, or the version is not
    ``TS_VERSION``. ``version`` is the compiler's own ``ts.version`` and ``where`` the package
    directory it was loaded from: output that does not say which compiler ran is not trusted.
    """
    try:
        data = json.loads(stdout)
    except ValueError:
        return None
    if not isinstance(data, dict):
        return None
    equal, before_errors, after_errors, version, where = (
        data.get(key) for key in ("equal", "before_errors", "after_errors", "version", "location")
    )
    if (
        isinstance(equal, bool)
        and type(before_errors) is int
        and type(after_errors) is int
        and version == TS_VERSION
        and isinstance(where, str)
        and where
    ):
        return equal, before_errors, after_errors, version, where
    return None


def _ts_verify(repo: Path, rel: str, before: str, after: str) -> Result | None:
    """Printer-based proof for JS/TS. None means "printer unavailable" (verify_file then fails)."""
    proc = _run_printer(repo, rel, before, after)
    if proc is None or proc.returncode == _TS_NOT_FOUND:
        return None
    if proc.returncode != 0:
        why = f"printer failed (exit {proc.returncode}): {proc.stderr.strip()[:500]}"
        return Result(rel, "ts-printer", False, why)
    verdict = _printer_verdict(proc.stdout)
    if verdict is None:
        return Result(rel, "ts-printer", False, "printer returned unreadable output")
    equal, before_errors, after_errors, version, where = verdict
    if before_errors or after_errors:
        # TypeScript skips the tokens it cannot parse, so two broken versions can print equal
        # while the code differs. Neither side may have a parse error.
        why = (
            "file does not parse cleanly as TypeScript/JavaScript "
            f"(before: {before_errors} errors, after: {after_errors} errors)"
        )
        return Result(rel, "ts-printer", False, why)
    if equal:
        return Result(rel, "ts-printer", True, f"ts-printer (typescript {version} from {where})")
    return Result(
        rel, "ts-printer", False, "code changed (printed output differs with comments removed)"
    )


TS_MISSING = (
    "TypeScript compiler not available; JS/TS files cannot be verified "
    f"(install with: npm install -g typescript@{TS_VERSION})"
)

_SYMLINK = "120000"


class BaseEntry(NamedTuple):
    """``rel``'s entry at a ref: its git mode, and its size when it is a blob (else None)."""

    mode: str
    size: int | None


def _base_entry(top: Path, ref: str, rel: str) -> BaseEntry | None:
    """The git mode of ``rel`` at ``ref`` and, for a blob, its size; None when it is absent.

    One ``git ls-tree -l``: the mode check needs the mode, and the size cap reads the size from
    the same answer, so the cap costs no git process. A git failure raises as ``_base_mode``
    says.
    """
    proc = run_git(top, "ls-tree", "-z", "-l", ref, "--", rel)
    if proc.returncode != 0:
        why = proc.stderr.decode("utf-8", "replace").strip()
        raise GitError(
            f"git ls-tree failed with exit {proc.returncode} for {rel} at {ref}: {why}", "ls-tree"
        )
    entry = proc.stdout.decode("utf-8", "surrogateescape").split("\0")[0]
    if not entry:
        return None
    fields = entry.split("\t", 1)[0].split()
    size = fields[3] if len(fields) == 4 and fields[1] == "blob" else ""
    return BaseEntry(fields[0], int(size) if size.isdigit() else None)


def _base_mode(top: Path, ref: str, rel: str) -> str | None:
    """The git mode of ``rel`` at ``ref`` (``100644``, ``100755``, ``120000``), or None.

    None means only "absent": ``git ls-tree`` succeeded and listed no entry for ``rel``. A git
    failure is not absence and raises ``GitError`` (``GitTimeout`` when git outlived its
    timeout), because a None on each side reads as "no mode change" (D74). The callers:
    ``_mode_guard`` treats None as "not a symlink in the base" and lets ``git diff --raw`` judge
    the mode (a path absent from ``ref`` reads as mode 000000 there, so it fails);
    ``verify_blobs`` hands both modes to ``_judge_stored``, which fails a None.
    """
    entry = _base_entry(top, ref, rel)
    return entry.mode if entry else None


def _entry_or_error(top: Path, ref: str, rel: str) -> BaseEntry | GitError | None:
    """``_base_entry``, with a ``GitError`` returned rather than raised (``GitTimeout`` raises).

    The size cap asks for the entry before the content is read, where the mode check used to
    ask after it. A git failure is held and raised by ``_held`` at the mode check's old place,
    so a file whose read fails first still fails with the same detail as before.
    """
    try:
        return _base_entry(top, ref, rel)
    except GitTimeout:
        raise
    except GitError as exc:
        return exc


def _held(entry: BaseEntry | GitError | None) -> str | None:
    """The mode of an ``_entry_or_error`` answer, raising the ``GitError`` it held."""
    if isinstance(entry, GitError):
        raise entry
    return entry.mode if entry else None


def _byte_limit(lang: Lang) -> int:
    return byte_limit(lang.verify_method, MAX_BYTES, MAX_PYTHON_BYTES)


def _too_large(rel: str, where: str, size: int, limit: int) -> Result:
    return Result(
        rel, "none", False, f"{TOO_LARGE}: {where} is {size} bytes, over the {limit}-byte cap"
    )


def _entry_too_large(
    rel: str, where: str, entry: BaseEntry | GitError | None, limit: int
) -> Result | None:
    """The ``TOO_LARGE`` failure when ``entry`` is a blob over ``limit``, else None."""
    size = entry.size if isinstance(entry, BaseEntry) else None
    return _too_large(rel, where, size, limit) if size is not None and size > limit else None


def _read_capped(path: Path, rel: str, limit: int) -> str | Result:
    """The work-tree file as text, or the failure: over ``limit``, unreadable or not UTF-8.

    ``lstat`` decides "too large" before a byte is read; the read then stops one byte past the
    cap, so a file that grows between the two is still refused, not read whole.
    """
    try:
        st = os.lstat(path)
        if stat.S_ISREG(st.st_mode) and st.st_size > limit:
            return _too_large(rel, "the working-tree file", st.st_size, limit)
        with open(path, "rb") as f:
            data = f.read(limit + 1)
        if len(data) > limit:
            return _too_large(rel, "the working-tree file", len(data), limit)
        # Bytes, then decode: keeps every "\r" so the line-ending guard can see it.
        return data.decode("utf-8")
    except (OSError, UnicodeDecodeError) as exc:
        return Result(rel, "none", False, f"cannot read edited file: {exc}")


#: The ``:<old mode> <new mode> `` head of each ``git diff --raw`` record. Any other shape (such
#: as a combined-diff ``::`` record) puts a colon in the old mode, so it differs and fails closed.
_RAW_MODES = re.compile(r"^:(\S+) (\S+) ", re.MULTILINE)


def _git_mode_change(top: Path, ref: str, rel: str, staged: bool) -> str | None:
    """Ask git whether ``rel`` has a different mode than at ``ref``. Return a detail, or None.

    ``staged`` compares the index with ``ref`` (``git diff --cached``); otherwise the work tree
    (``git diff``). Git applies its own rules, ``core.fileMode`` included, so a bit the work tree
    cannot record is not a change, while one staged with ``update-index --chmod`` or
    ``add --chmod`` is. A path that left the index (``git rm --cached``) reads as mode 000000.
    """
    where = "index" if staged else "working tree"
    args = ["--literal-pathspecs", "diff", "--raw", "--no-renames"]
    proc = run_git(top, *args, *(["--cached"] if staged else []), ref, "--", rel)
    if proc.returncode != 0:
        return f"cannot compare the {where} file mode with {ref}: git diff failed"
    for old, new in _RAW_MODES.findall(proc.stdout.decode("utf-8", "surrogateescape")):
        if old != new:
            return f"file mode changed: {old} -> {new} ({where})"
    return None


def _mode_guard(top: Path, ref: str, rel: str, base: BaseEntry | GitError | None) -> str | None:
    """Fail a symlink on either side, or any mode change that git reports against ``ref``.

    A symlink is found from the base mode and ``lstat``. Every other mode change is git's call,
    not ``lstat``'s: ``git diff --raw`` (work tree vs ``ref``) and ``git diff --cached --raw``
    (index vs ``ref``) both run, so git applies its own ``core.fileMode`` rule. A plain
    ``chmod`` that git does not record passes; an executable bit staged with
    ``update-index --chmod`` or ``add --chmod`` fails, as does one in the work tree by default.
    ``base`` is ``rel``'s ``_entry_or_error`` answer at ``ref``, read once for the size cap too.
    """
    mode = _held(base)
    try:
        st = os.lstat(top / rel)
    except OSError:
        return None  # a missing file is reported by the read below
    linked = stat.S_ISLNK(st.st_mode)
    if mode == _SYMLINK or linked:
        now = "a symlink" if linked else "not a symlink"
        return f"symlink: file mode {mode} in base, the working-tree path is {now}"
    return _git_mode_change(top, ref, rel, staged=False) or _git_mode_change(
        top, ref, rel, staged=True
    )


MIGRATION = (
    "SQL migration: never commented, because migration tools checksum applied files (restore it)"
)


def _judgeable(rel: str) -> Lang | Result:
    """The language of ``rel``, or the failure for a path no method may judge.

    No method judges a file with no known comment syntax, or a SQL migration.
    """
    lang = detect(rel)
    if lang is None:
        return Result(rel, "none", False, "no known comment syntax for this file type")
    if is_migration(rel):
        return Result(rel, "none", False, MIGRATION)
    return lang


def _checked_top(
    repo: Path, rel: str, top: Path | None, attrs_checked: Collection[str] | None
) -> Path | Result:
    """The work-tree root to judge ``rel`` in, or the failure that ends its judgment.

    ``top`` is the root a caller already resolved (``toplevel`` is not asked again).
    ``attrs_checked`` is the set of paths one ``attribute_source_problem`` call passed in the
    caller's current step: ``rel`` in it skips this file's own check. Anything else (no set, or a
    set without ``rel``) runs the check here, so a direct caller, or one whose batch did not
    cover ``rel``, is never passed unchecked. A caller whose batched check found a problem must
    fail every path itself and not call this (D74); an empty set does that safely too.
    """
    if top is None:
        top = toplevel(repo)
        if top is None:
            return Result(rel, "none", False, f"not inside a git work tree: {repo}")
    if attrs_checked is None or rel not in attrs_checked:
        why = attribute_source_problem(top, rel)
        if why:
            return Result(rel, "none", False, why)
    return top


def verify_file(
    repo: Path,
    rel: str,
    before_ref: str = "HEAD",
    *,
    top: Path | None = None,
    attrs_checked: Collection[str] | None = None,
) -> Result:
    """Compare the working-tree ``rel`` with ``before_ref``. See module docstring.

    ``rel`` is relative to the top level of the work tree that contains ``repo``. A SQL
    migration (``inventory.is_migration``) always fails: the inventory never offers one, and a
    comment in it breaks the tools that checksum it. ``top`` and ``attrs_checked`` let a caller
    that judges many files run ``toplevel`` and the attribute check once (``_checked_top``).
    """
    lang = _judgeable(rel)
    if isinstance(lang, Result):
        return lang
    found = _checked_top(repo, rel, top, attrs_checked)
    if isinstance(found, Result):
        return found
    top = found
    limit = _byte_limit(lang)
    entry = _entry_or_error(top, before_ref, rel)
    big = _entry_too_large(rel, f"the file in {before_ref}", entry, limit)
    if big:
        return big
    before = git_show(top, before_ref, rel)
    if before is None:
        return Result(rel, "none", False, f"file is not in {before_ref} (or is not UTF-8)")
    why = _mode_guard(top, before_ref, rel, entry)
    if why:
        return Result(rel, "none", False, why)
    after = _read_capped(top / rel, rel, limit)
    if isinstance(after, Result):
        return after
    return _judge(top, rel, before, after, lang)


def verify_files(repo: Path, rels: list[str], before_ref: str = "HEAD") -> list[Result]:
    """``verify_file`` for each of ``rels``, with one attribute check for all of them.

    A problem the batched check finds (or a git it runs that fails) fails every path of the
    batch with that reason, never only the paths under the offending file (D74).
    """
    top = toplevel(repo)
    if top is None or not rels:
        return [verify_file(repo, rel, before_ref) for rel in rels]
    why = attribute_source_problem(top, rels)
    if why:
        return attribute_failures(rels, why)
    checked = frozenset(rels)
    return [verify_file(top, rel, before_ref, top=top, attrs_checked=checked) for rel in rels]


def attribute_failures(rels: Iterable[str], why: str) -> list[Result]:
    """Every path of a batch failed by the batch's attribute problem ``why`` (D74)."""
    return [_judgeable_or(rel, why) for rel in rels]


def _judgeable_or(rel: str, why: str) -> Result:
    """The failure no method may judge ``rel`` past (``_judgeable``), else ``why``.

    Kept first so a file reports the same reason whether it was judged alone or in a batch.
    """
    lang = _judgeable(rel)
    return lang if isinstance(lang, Result) else Result(rel, "none", False, why)


def verify_blobs(
    repo: Path,
    base: str,
    head: str,
    rel: str,
    *,
    top: Path | None = None,
    attrs_checked: Collection[str] | None = None,
) -> Result:
    """Compare ``rel`` as committed at ``head`` with ``base``, reading both from git objects.

    The work tree, the index and ``git status`` play no part, so an ``assume-unchanged`` or
    ``skip-worktree`` flag, a stale stat cache or a filesystem monitor cannot make a committed
    change look like the comment-only bytes on disk (SE-H1). Both sides are the blobs exactly as
    git stores them (``git_blob``, no filters): the change a commit makes is the change between
    stored bytes, and attributes the work tree holds today cannot convert it away, so a committed
    LF -> CRLF change fails the line-ending guard (review fix 1). The attribute sources are
    checked as ``verify_file`` checks them (``top`` and ``attrs_checked`` too), so the two judges
    refuse the same repositories. The mode check is the committed one: a symlink on either side,
    or any mode that differs between the two commits, fails.
    """
    lang = _judgeable(rel)
    if isinstance(lang, Result):
        return lang
    found = _checked_top(repo, rel, top, attrs_checked)
    if isinstance(found, Result):
        return found
    top = found
    limit = _byte_limit(lang)
    entries = (_entry_or_error(top, base, rel), _entry_or_error(top, head, rel))
    texts: list[str] = []
    for ref, entry in zip((base, head), entries):
        big = _entry_too_large(rel, f"the file in {ref}", entry, limit)
        if big:
            return big
        text = git_blob(top, ref, rel)
        if text is None:
            return Result(rel, "none", False, f"file is not in {ref} (or is not UTF-8)")
        texts.append(text)
    old, new = _held(entries[0]), _held(entries[1])
    return _judge_stored(top, rel, texts[0], texts[1], (old, new), head, lang)


def verify_blob_batch(
    top: Path,
    base: str,
    head: str,
    rels: list[str],
    trees: tuple[Mapping[str, TreeBlob], Mapping[str, TreeBlob]],
    *,
    attrs_checked: Collection[str] | None = None,
) -> list[Result]:
    """``verify_blobs`` for each of ``rels`` in the work-tree root ``top``, from batched reads.

    ``trees`` is ``tree_blobs`` of ``base`` and of ``head`` over (at least) ``rels``. The blobs
    are read through ``read_blobs``, as few calls as ``_READ_BUDGET`` allows (one for files of
    ordinary size). The checks, their order and their details are ``verify_blobs``'s: no known
    comment syntax or a migration, the attribute check for a path not in ``attrs_checked``, then
    per side (base, then head) absent, over the byte cap (from the tree's size, so the blob is
    never read) or not UTF-8, then the committed mode check and the language's proof
    (``_judge_stored``). A path absent from a tree has no mode there, which ``verify_blobs``
    never reaches either: its blob read fails first.

    ``GitError`` from ``read_blobs`` propagates; the caller fails every path of ``rels`` on it
    (D74). Results come back in the order of ``rels``.
    """
    results: dict[str, Result] = {}
    langs: dict[str, Lang] = {}
    for rel in rels:
        lang = _judgeable(rel)
        if isinstance(lang, Result):
            results[rel] = lang
            continue
        found = _checked_top(top, rel, top, attrs_checked)
        if isinstance(found, Result):
            results[rel] = found
            continue
        langs[rel] = lang
    group: dict[str, Lang] = {}
    held = 0
    for rel, lang in langs.items():
        size = sum(entry.size for entry in _sides_to_read(rel, lang, trees))
        if group and held + size > _READ_BUDGET:
            results.update(_judge_group(top, base, head, group, trees))
            group, held = {}, 0
        group[rel] = lang
        held += size
    results.update(_judge_group(top, base, head, group, trees))
    return [results[rel] for rel in rels]


#: Blob bytes one ``read_blobs`` call of ``verify_blob_batch`` may return. The stdout of
#: ``cat-file --batch`` and the decoded texts are both held while a group is judged, so a round of
#: 128 files at the 16 MiB cap would otherwise hold 4 GiB. One file always fits, whatever its size.
_READ_BUDGET = 64 * 1024 * 1024


def _sides_to_read(
    rel: str, lang: Lang, trees: tuple[Mapping[str, TreeBlob], Mapping[str, TreeBlob]]
) -> list[TreeBlob]:
    """The blobs of ``rel`` that ``verify_blobs`` would read: base, then head, stopping at the
    first side that is absent or over the byte cap, whose failure needs no content."""
    found: list[TreeBlob] = []
    for side in trees:
        entry = side.get(rel)
        if entry is None or entry.size > _byte_limit(lang):
            break
        found.append(entry)
    return found


def _judge_group(
    top: Path,
    base: str,
    head: str,
    group: Mapping[str, Lang],
    trees: tuple[Mapping[str, TreeBlob], Mapping[str, TreeBlob]],
) -> dict[str, Result]:
    """One ``read_blobs`` call for ``group``, then each file's checks in ``verify_blobs``' order."""
    wanted = [
        entry.oid for rel, lang in group.items() for entry in _sides_to_read(rel, lang, trees)
    ]
    texts = read_blobs(top, wanted)
    results: dict[str, Result] = {}
    for rel, lang in group.items():
        limit = _byte_limit(lang)
        sides: list[str] = []
        for ref, tree in zip((base, head), trees):
            entry = tree.get(rel)
            text = None
            if entry is not None and entry.size > limit:
                results[rel] = _too_large(rel, f"the file in {ref}", entry.size, limit)
                break
            if entry is not None:
                text = texts.get(entry.oid)
            if text is None:
                results[rel] = Result(rel, "none", False, f"file is not in {ref} (or is not UTF-8)")
                break
            sides.append(text)
        else:
            modes = (trees[0][rel].mode, trees[1][rel].mode)
            results[rel] = _judge_stored(top, rel, sides[0], sides[1], modes, head, lang)
    return results


def _judge_stored(
    top: Path,
    rel: str,
    before: str,
    after: str,
    modes: tuple[str | None, str | None],
    head: str,
    lang: Lang,
) -> Result:
    """The committed mode check (no symlink, no mode change), then ``_judge``.

    A None mode (``_base_mode`` found no entry) fails: an unknown mode is not "unchanged", and
    two unknowns would otherwise compare equal (D74).
    """
    old, new = modes
    if old is None or new is None:
        return Result(rel, "none", False, f"file mode unknown: {old} in base, {new} in {head}")
    if _SYMLINK in (old, new):
        return Result(rel, "none", False, f"symlink: file mode {old} in base, {new} in {head}")
    if old != new:
        return Result(rel, "none", False, f"file mode changed: {old} -> {new} (committed)")
    return _judge(top, rel, before, after, lang)


def verify_blob_ids(
    repo: Path,
    rel: str,
    before: tuple[str, str],
    after: tuple[str, str],
    *,
    top: Path | None = None,
    attrs_checked: Collection[str] | None = None,
) -> Result:
    """Compare two stored blobs of ``rel``, each named by ``(mode, object id)``.

    ``verify_blobs`` for a base that is no longer a commit in this repository: after a squash or
    rebase merge, the docs commit is gone but its blobs are in the merged tree, and
    ``manifest.json`` records their ids. Both sides are read as git stores them, the mode check
    is the committed one, and the attribute sources are checked as ``verify_blobs`` checks them
    (``top`` and ``attrs_checked`` too). A blob missing from the object store fails: what cannot
    be read cannot be proven. A blob over the byte cap fails before it is read: one
    ``cat-file --batch-check`` (``blob_sizes``) gives both sizes.
    """
    from .manifest import blob_text

    lang = _judgeable(rel)
    if isinstance(lang, Result):
        return lang
    found = _checked_top(repo, rel, top, attrs_checked)
    if isinstance(found, Result):
        return found
    top = found
    limit = _byte_limit(lang)
    sizes = blob_sizes(top, [before[1], after[1]])
    texts = []
    for label, (_mode, oid), size in zip(("recorded", "current"), (before, after), sizes):
        if size is not None and size > limit:
            return _too_large(rel, f"the {label} blob {oid}", size, limit)
        text = blob_text(top, oid)
        if text is None:
            return Result(
                rel,
                "none",
                False,
                f"{label} blob {oid} is missing from the object store, or is not UTF-8",
            )
        texts.append(text)
    return _judge_stored(top, rel, texts[0], texts[1], (before[0], after[0]), after[1], lang)


def _diff_too_large(rel: str, before: str, after: str, diff: LineDiff, lang: Lang) -> Result | None:
    """The ``TOO_LARGE`` failure for texts or a diff the verifier will not judge, else None.

    The byte caps were checked before the read from the sizes git and ``lstat`` gave; a text can
    still come out longer than the cap (a checkout filter, or a blob whose size git did not
    report), and a character is at least one byte, so a text longer than the cap in characters
    is over it in bytes. Then the line and pair caps, which need the lines and are checked before
    difflib runs: difflib's cost is the pairs of equal lines (``limits.matching_pairs``), and the
    count is taken only when the product of the line counts could exceed the cap.
    """
    limit = _byte_limit(lang)
    for where, text in (("the base version", before), ("the edited version", after)):
        if len(text) > limit:
            return Result(rel, "none", False, f"{TOO_LARGE}: {where} is over the {limit}-byte cap")
    a, b = len(diff.a), len(diff.b)
    if a + b > MAX_DIFF_LINES:
        return Result(
            rel,
            "none",
            False,
            f"{TOO_LARGE}: {a + b} lines on the two sides, over the {MAX_DIFF_LINES}-line cap",
        )
    if a * b > MAX_DIFF_PAIRS:
        pairs = matching_pairs(diff.a, diff.b)
        if pairs > MAX_DIFF_PAIRS:
            return Result(
                rel,
                "none",
                False,
                f"{TOO_LARGE}: {pairs} pairs of equal lines, over the {MAX_DIFF_PAIRS} cap",
            )
    return None


def _judge(top: Path, rel: str, before: str, after: str, lang: Lang) -> Result:
    """The language's proof, then the guards every method shares (and comment-lines' own).

    The size caps first (``_diff_too_large``). Then one ``LineDiff`` for the whole judgment: its
    opcodes are built at most once, by the first consumer that reads them, and every other
    consumer reads the same ones.
    """
    diff = LineDiff.of(before, after)
    big = _diff_too_large(rel, before, after, diff, lang)
    if big:
        return big
    result = _method_result(top, rel, before, after, lang, diff)
    if not result.ok:
        return result
    why = common_guards(rel, before, after, lang, diff)
    if why is None and result.method == "comment-lines":
        why = context_guard(before, after, lang, diff)
    return Result(rel, result.method, False, why) if why else result


def _method_result(
    repo: Path, rel: str, before: str, after: str, lang: Lang, diff: LineDiff | None = None
) -> Result:
    """Run the language's own proof: python-ast, ts-printer (no fallback) or comment-lines."""
    if lang.verify_method == "python-ast":
        return _python(rel, before, after)
    if lang.verify_method == "ts-printer":
        return _ts_verify(repo, rel, before, after) or Result(rel, "none", False, TS_MISSING)
    return _comment_lines(rel, before, after, lang, diff)


#: Documentation the skill writes, which is never verified. Markdown only: ``.txt`` is also
#: ``requirements.txt`` and ``CMakeLists.txt``, ``.mdx`` is JSX and ``.rst`` has directives.
DOC_SUFFIXES = (".md",)


@functools.lru_cache(maxsize=1)
def _skill_output() -> frozenset[str]:
    """Every path a build writes under ``explorer/``: the app's own files, read once from the
    template, and the data files ``write_explorer_data`` writes."""
    from .build import DATA_DIR, DATA_FILES, TEMPLATE_DIR, template_files

    app = {f"{OUTPUT_DIR}/{rel}" for rel in template_files(TEMPLATE_DIR)}
    return frozenset(app | {f"{OUTPUT_DIR}/{DATA_DIR}/{name}" for name in DATA_FILES})


def is_explorer_output_name(path: str) -> bool:
    """True for a path a build writes under ``explorer/``, whoever owns the directory."""
    return path in _skill_output()


def is_exempt(path: str, top: Path) -> bool:
    """True for a path the verifier never judges: Markdown, and the skill's own explorer output.

    ``path`` is relative to ``top``, the top level of the work tree. The explorer output is the
    app's own files exactly as ``build.install_template`` copies them from the template, plus
    the data files ``build.write_explorer_data`` writes into ``explorer/data/``, and only while
    ``build.is_our_explorer`` holds for ``top/explorer``: its ``state.json`` has exactly the
    keys a build writes and the hash of the ``model.json`` beside it. A target's own
    ``explorer/app.js`` or ``state.json`` is not ours because of its name. Every other path
    under ``explorer/`` (``explorer/data/loader.js``, say) is the target's and is always judged.
    Markdown is exempt anywhere, by name only: a symlink or any other entry named ``*.md`` is
    exempt whatever it holds or points at. This is the one definition of the exempt set:
    ``changed_files`` and ``changes`` leave these paths out, and ``commit --no-content-check``
    refuses every other path.
    """
    if path.lower().endswith(DOC_SUFFIXES):
        return True
    if not is_explorer_output_name(path):
        return False
    from .build import is_our_explorer

    return is_our_explorer(top / OUTPUT_DIR)


def _git_paths(repo: Path, *args: str) -> list[str]:
    """The NUL-separated paths git lists. ``CalledProcessError`` on a non-zero exit (the callers
    catch that), ``GitTimeout`` when git outlives its timeout: never a partial list."""
    proc = run_git(repo, *args)
    if proc.returncode != 0:
        raise subprocess.CalledProcessError(proc.returncode, proc.args, proc.stdout, proc.stderr)
    return [p for p in proc.stdout.decode("utf-8", "surrogateescape").split("\0") if p]


def changed_files(repo: Path, ref: str) -> list[str]:
    """Every path that differs from ``ref`` in the working tree, plus untracked, unignored files.

    Paths are relative to the top level of the work tree that contains ``repo``, whatever
    directory inside it ``repo`` names. Only the explorer output and markdown (``DOC_SUFFIXES``)
    are left out. Everything else is returned, including files with no known comment syntax,
    new files and deleted files: ``verify_file`` fails each of those, so ``verify --changed``
    cannot pass a change it did not check. Renames are listed as a delete plus an add
    (``--no-renames``), so both sides show.
    """
    top = toplevel(repo)
    if top is None:
        raise NotADirectoryError(f"not inside a git work tree: {repo}")
    tracked = _git_paths(top, "diff", "--name-only", "--no-renames", "-z", ref, "--")
    untracked = _git_paths(top, "ls-files", "--others", "--exclude-standard", "-z")
    return sorted(p for p in set(tracked) | set(untracked) if not is_exempt(p, top))


def tracked_files(repo: Path) -> list[str]:
    """Every tracked path that is not exempt, sorted: what ``changed_files`` would list for a base
    that has none of them.

    Paths are relative to the top level of the work tree that contains ``repo``. A tracked file
    deleted from the work tree is listed (the index still has it); the reader decides what to do
    with it. Untracked and ignored files are not.
    """
    top = toplevel(repo)
    if top is None:
        raise NotADirectoryError(f"not inside a git work tree: {repo}")
    return sorted(p for p in set(_git_paths(top, "ls-files", "-z")) if not is_exempt(p, top))
