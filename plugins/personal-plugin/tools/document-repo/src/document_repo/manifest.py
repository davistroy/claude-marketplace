"""The content-addressed record of the files the docs describe: ``explorer/data/manifest.json``.

``state.json`` names the commit the docs were built from (``source_commit``). That commit is the
docs branch's own, and a squash or rebase merge leaves it on no branch: a fresh clone never has
it, and the machine that made it loses it when git prunes unreachable objects. An update that
needs the commit then cannot run.

The manifest records, for every tracked entry of that commit except the files a build writes
under ``explorer/`` (``verify.is_explorer_output_name``), its path, mode and object id. A target's
own file under ``explorer/`` is recorded like any other, so ``changes`` judges it as ``verify``
does. A squash or rebase merge carries the same blobs (the merged tree holds the
commented files byte for byte), so the ids stay valid after the commit is gone. ``changes``
compares HEAD's tree with the manifest, the comment-only proof reads the old side by blob id, and
``remap`` maps lines from blob to blob. ``source_commit`` stays for display and links.

The file is validated strictly before any of that: a closed key set, a full commit hash, every
id a full object name of the same length, every mode one git writes, and every path a safe
relative POSIX path, sorted and unique. While ``source_commit`` is still in the repository the
manifest must equal its tree (``require_matches_commit``): the manifest stands in for the commit
only when the commit is gone. ``build`` writes it and records its sha256 in
``state.json`` (``manifest_hash``), which ``load_manifest`` checks, so the manifest is owned and
vouched for exactly like ``model.json``.
"""

from __future__ import annotations

import hashlib
import json
import os
import re
import stat
import subprocess
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from .verify import is_explorer_output_name

MANIFEST_FILE = "manifest.json"
MANIFEST_VERSION = 1
MANIFEST_KEYS = frozenset({"manifest_version", "source_commit", "entries"})
ENTRY_KEYS = frozenset({"path", "mode", "oid"})
#: The modes ``git ls-tree`` prints for a leaf, and the object type each one names.
MODES = {"100644": "blob", "100755": "blob", "120000": "blob", "160000": "commit"}
#: A manifest is about 100 bytes per file; a bigger file is never parsed.
MANIFEST_SIZE_CAP = 64 << 20
_OID = re.compile(r"[0-9a-f]{40}|[0-9a-f]{64}")


@dataclass(frozen=True)
class Entry:
    """One tracked path: its git mode and object id."""

    mode: str
    oid: str

    @property
    def kind(self) -> str:
        """``file``, ``link`` or ``submodule``: a change between kinds is a type change."""
        return {"120000": "link", "160000": "submodule"}.get(self.mode, "file")


def _git(top: Path, *args: str) -> subprocess.CompletedProcess[bytes]:
    return subprocess.run(
        ["git", "--no-optional-locks", "-C", str(top), *args],
        capture_output=True,
        env={**os.environ, "GIT_LITERAL_PATHSPECS": "1"},
    )


def resolve_commit(top: Path, ref: str) -> str | None:
    """The full lowercase hash of the commit ``ref`` names, or None when it is not one here."""
    if not ref or ref.startswith("-"):
        return None
    proc = _git(top, "rev-parse", "--verify", "--quiet", f"{ref}^{{commit}}")
    if proc.returncode != 0:
        return None
    return proc.stdout.decode("ascii", "replace").strip().lower()


def tree_entries(top: Path, commit: str, *, build_output: bool = False) -> dict[str, Entry]:
    """Every leaf of ``commit``'s tree, as ``{path: Entry}``.

    The files a build writes under ``explorer/`` are left out unless ``build_output``: they
    change with every build and are judged by ``verify.is_exempt`` where they matter. Every
    other path under ``explorer/`` is the target's and is kept.

    Paths are decoded with ``surrogateescape``, so a name that is not UTF-8 survives the round
    trip to JSON (written with ``ensure_ascii``) and back to git. Raises ``ValueError`` when git
    fails or prints a record this does not understand.
    """
    proc = _git(top, "ls-tree", "-r", "-z", "--full-tree", commit)
    if proc.returncode != 0:
        why = proc.stderr.decode("utf-8", "replace").strip()
        raise ValueError(f"git ls-tree failed for {commit}: {why}")
    raw = proc.stdout
    if raw and not raw.endswith(b"\0"):
        raise ValueError("unexpected git ls-tree output: it is cut off before its last NUL")
    entries: dict[str, Entry] = {}
    for record in raw.split(b"\0")[:-1]:
        head, tab, name = record.partition(b"\t")
        fields = head.split(b" ")
        if not tab or not name or len(fields) != 3:
            raise ValueError(f"unexpected git ls-tree output: {record[:200]!r}")
        mode, kind, oid = (f.decode("ascii", "replace") for f in fields)
        if MODES.get(mode) != kind or not _OID.fullmatch(oid):
            raise ValueError(f"unexpected git ls-tree entry: {record[:200]!r}")
        path = name.decode("utf-8", "surrogateescape")
        if build_output or not is_explorer_output_name(path):
            entries[path] = Entry(mode, oid)
    return entries


def record_manifest(top: Path, ref: str) -> dict[str, Any]:
    """The manifest of commit ``ref`` in the work tree ``top``; ``ValueError`` for no commit."""
    commit = resolve_commit(top, ref)
    if commit is None:
        raise ValueError(f"source_commit {ref!r} is not a commit in {top}")
    entries = tree_entries(top, commit)
    return {
        "manifest_version": MANIFEST_VERSION,
        "source_commit": commit,
        "entries": [
            {"path": path, "mode": entries[path].mode, "oid": entries[path].oid}
            for path in sorted(entries)
        ],
    }


def manifest_bytes(manifest: Any) -> bytes:
    """The manifest as ``build`` writes it, and as ``manifest_hash`` hashes it.

    ASCII (``ensure_ascii``), so a path that is not UTF-8 is written as ``\\udcXX`` escapes and
    reads back as the same string.
    """
    return (json.dumps(manifest, indent=2, ensure_ascii=True) + "\n").encode("ascii")


def _safe_path(path: str) -> bool:
    """A relative POSIX path git could list: no leading ``/``, no empty, ``.`` or ``..`` part."""
    parts = path.split("/")
    return (
        bool(path)
        and "\\" not in path
        and "\0" not in path
        and all(part not in ("", ".", "..") for part in parts)
    )


def validate_manifest(manifest: Any) -> list[str]:
    """Every reason ``manifest`` is not one ``record_manifest`` could write; [] when valid."""
    if not isinstance(manifest, dict):
        return ["manifest: expected a JSON object"]
    keys = set(manifest)
    errors = [f"manifest: unknown field {k!r}" for k in sorted(keys - MANIFEST_KEYS)]
    errors += [f"manifest: missing {k!r}" for k in sorted(MANIFEST_KEYS - keys)]
    if errors:
        return errors
    version = manifest["manifest_version"]
    if type(version) is not int or version != MANIFEST_VERSION:
        errors.append(f"manifest: manifest_version must be {MANIFEST_VERSION}, not {version!r}")
    commit = manifest["source_commit"]
    if not isinstance(commit, str) or not _OID.fullmatch(commit):
        errors.append(f"manifest: source_commit {commit!r} is not a full lowercase commit hash")
        commit = None
    entries = manifest["entries"]
    if not isinstance(entries, list):
        return [*errors, "manifest: entries must be a list"]
    previous: str | None = None
    for n, entry in enumerate(entries):
        where = f"manifest: entries[{n}]"
        if not isinstance(entry, dict) or set(entry) != ENTRY_KEYS:
            errors.append(f"{where}: expected exactly the keys {sorted(ENTRY_KEYS)}")
            continue
        path, mode, oid = entry["path"], entry["mode"], entry["oid"]
        if not isinstance(path, str) or not _safe_path(path) or is_explorer_output_name(path):
            errors.append(f"{where}: unsafe path, or a file the build writes: {path!r}")
            continue
        if previous is not None and path <= previous:
            errors.append(f"{where}: {path!r} is not sorted after {previous!r}, or repeats it")
        previous = path
        if mode not in MODES:
            errors.append(f"{where}: unknown mode {mode!r}")
        if not isinstance(oid, str) or not _OID.fullmatch(oid):
            errors.append(f"{where}: {oid!r} is not a full lowercase object id")
        elif commit is not None and len(oid) != len(commit):
            errors.append(f"{where}: {oid!r} is not the hash length of source_commit")
    return errors


def entries_of(manifest: dict[str, Any]) -> dict[str, Entry]:
    """``{path: Entry}`` of a manifest that ``validate_manifest`` accepted."""
    return {e["path"]: Entry(e["mode"], e["oid"]) for e in manifest["entries"]}


def _no_duplicate_keys(pairs: list[tuple[str, Any]]) -> dict[str, Any]:
    keys = [k for k, _ in pairs]
    if len(keys) != len(set(keys)):
        raise ValueError(f"duplicate key in {sorted(keys)}")
    return dict(pairs)


def parse_manifest(data: bytes, where: str) -> dict[str, Any]:
    """Parse and validate manifest bytes; ``ValueError`` naming ``where`` on any problem.

    A key that appears twice in one object is an error, not "the last one wins".
    """
    try:
        manifest = json.loads(data.decode("utf-8"), object_pairs_hook=_no_duplicate_keys)
    except (ValueError, RecursionError) as exc:
        raise ValueError(f"{where}: {exc}") from None
    errors = validate_manifest(manifest)
    if errors:
        raise ValueError(f"{where} is invalid:\n" + "\n".join(errors))
    return dict(manifest)


def _read_capped(path: Path) -> bytes:
    """The bytes of ``path``: a regular file (no symlink) under the size cap, or ``ValueError``."""
    try:
        st = path.lstat()
    except OSError as exc:
        raise ValueError(f"{path}: {exc}") from None
    if not stat.S_ISREG(st.st_mode):
        raise ValueError(f"{path} is not a regular file")
    if st.st_size > MANIFEST_SIZE_CAP:
        raise ValueError(f"{path} is over {MANIFEST_SIZE_CAP} bytes, so it is not a manifest")
    try:
        return path.read_bytes()
    except OSError as exc:
        raise ValueError(f"{path}: {exc}") from None


def read_manifest_file(path: Path) -> dict[str, Any]:
    """Read and validate a manifest file: a regular file (no symlink) under the size cap."""
    return parse_manifest(_read_capped(path), str(path))


def _sha256(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def manifest_matches(path: Path, digest: str) -> bool:
    """True when ``path`` hashes to ``digest`` as written, or re-serialised by ``manifest_bytes``.

    The second form keeps a CRLF checkout or a hook that re-indents JSON ours, as for
    ``model.json``. Never raises; a file that is missing, a symlink, too big or unparseable does
    not match. The file is read once, and parsed only when the raw bytes do not match.
    """
    try:
        data = _read_capped(path)
        if _sha256(data) == digest:
            return True
        canonical = manifest_bytes(json.loads(data.decode("utf-8")))
    except (ValueError, RecursionError):
        return False
    return _sha256(canonical) == digest


def load_manifest(data_dir: Path, state: dict[str, Any]) -> dict[str, Any] | None:
    """The manifest ``state`` vouches for, or None for a state written before manifests.

    ``ValueError`` (fail closed) when ``state`` names a manifest that is missing, does not match
    its ``manifest_hash``, is invalid, or describes another commit than ``state`` does. The file
    is read once and parsed once (a manifest can run to megabytes): the raw bytes are hashed,
    then the strict parse serves both the canonical-hash fallback and the result.
    """
    digest = state.get("manifest_hash")
    if digest is None:
        return None
    path = data_dir / MANIFEST_FILE
    mismatch = ValueError(
        f"{path} is missing or does not match the manifest_hash in state.json (a merge that "
        "took the two files from different sides?): restore explorer/data from one side, or "
        "run a full rebuild"
    )
    if not isinstance(digest, str):
        raise mismatch
    try:
        data = _read_capped(path)
    except ValueError:
        raise mismatch from None
    if _sha256(data) == digest:
        manifest = parse_manifest(data, str(path))
    else:
        try:
            manifest = parse_manifest(data, str(path))
        except ValueError:
            raise mismatch from None
        if _sha256(manifest_bytes(manifest)) != digest:
            raise mismatch
    since = state.get("source_commit")
    if not isinstance(since, str) or manifest["source_commit"] != since.lower():
        raise ValueError(
            f"{path} describes commit {manifest['source_commit']}, but state.json names "
            f"{since!r}: restore explorer/data from one side, or run a full rebuild"
        )
    return manifest


def require_matches_commit(top: Path, manifest: dict[str, Any]) -> None:
    """Refuse a manifest whose ``source_commit`` is here but whose entries are not its tree.

    The manifest is trusted in place of the commit only when the commit is gone (a squash or
    rebase merge). While the commit can be read, its tree is the truth, and a manifest that
    differs from it (an edited oid with ``manifest_hash`` recomputed, say) is refused, never
    preferred. ``ValueError`` names up to five differing paths; a commit whose tree git cannot
    list is refused too.
    """
    sha = manifest["source_commit"]
    kind = _git(top, "cat-file", "-t", sha)
    if kind.returncode == 0 and kind.stdout.strip() != b"commit":
        # An object that exists but is not a commit (a blob or tree id written in to make the
        # commit look "gone") is refused, never read as a squash merge.
        found = kind.stdout.decode("ascii", "replace").strip()
        raise ValueError(
            f"source_commit {sha} names a {found}, not a commit: restore explorer/data from git, "
            "or run a full rebuild"
        )
    commit = resolve_commit(top, sha)
    if commit is None:
        return
    actual = tree_entries(top, commit)
    recorded = entries_of(manifest)
    if recorded != actual:
        differ = sorted(
            p for p in recorded.keys() | actual.keys() if recorded.get(p) != actual.get(p)
        )
        shown = ", ".join(differ[:5]) + (" ..." if len(differ) > 5 else "")
        raise ValueError(
            f"the manifest does not match the tree of source_commit {commit} ({shown}): it was "
            "edited or built from another tree; restore explorer/data from git, or run a full "
            "rebuild"
        )


def blob_present(top: Path, oid: str) -> bool:
    """True when the object ``oid`` is in this repository's object store."""
    return _git(top, "cat-file", "-e", oid).returncode == 0


def blob_text(top: Path, oid: str, path: str | None = None) -> str | None:
    """Blob ``oid`` as UTF-8 text, or None when it is missing or not UTF-8.

    With ``path``, the bytes go through the same filters a checkout of ``path`` would apply
    (``cat-file --filters``), as ``verify.git_show`` reads a file at a commit. Without it they are
    the bytes git stores, as ``verify.git_blob`` reads them.
    """
    if path is None:
        args = ["cat-file", "blob", oid]
    else:
        args = ["cat-file", "--filters", f"--path={path}", oid]
    proc = _git(top, *args)
    if proc.returncode != 0:
        return None
    try:
        return proc.stdout.decode("utf-8")
    except UnicodeDecodeError:
        return None
