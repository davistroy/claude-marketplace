"""Command-line front end for the document-repo tool.

Each subcommand is a thin wrapper: parse arguments, call one library
function, print JSON. Exit codes: 0 success, 1 a check failed (for example a
file changed in more than its comments), 2 bad input, 3 the contract the caller
expects (``--expect-contract``) is not this tool's.
"""

from __future__ import annotations

import argparse
import json
import os
import sys
from collections.abc import Sequence
from pathlib import Path
from typing import Any

from . import CONTRACT_VERSION, __version__


def emit(obj: Any, out: Path | None = None) -> None:
    """Write ``obj`` as pretty JSON to ``out``, or to stdout when ``out`` is None.

    A path that is not valid UTF-8 reaches here as a surrogate escape (git output is decoded
    with ``surrogateescape``). It is written back as its original bytes rather than crashing the
    writer after the work is done.
    """
    text = json.dumps(obj, indent=2, ensure_ascii=False) + "\n"
    if out is None:
        # Write UTF-8 bytes directly: a Windows console may use a legacy code page that cannot
        # encode the text.
        buffer = getattr(sys.stdout, "buffer", None)
        if buffer is not None:
            # Flush text already buffered on the text layer so output stays in order.
            sys.stdout.flush()
            buffer.write(text.encode("utf-8", "surrogateescape"))
            buffer.flush()
        else:
            sys.stdout.write(text)
        return
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_text(text, encoding="utf-8", errors="surrogateescape")


def git_failure(cmd: str, exc: BaseException) -> str:
    """The one stderr line for a failure: ``<cmd>: git <subcommand> ...``, no newline.

    Any other exception gets ``<cmd>: <message>``.

    The subcommand comes from ``GitError.subcommand``, else from a leading ``git <word>`` in the
    message. Whitespace is collapsed so git's multi-line stderr stays one line.
    """
    import re

    from .gitrun import GitError

    if not isinstance(exc, GitError):  # a handler's except clause also catches OSError and the like
        return f"{cmd}: {exc}"
    message = " ".join(str(exc).split())[:500]
    sub = getattr(exc, "subcommand", None)
    if not sub:
        found = re.match(r"git (\S+)", message)
        sub = found.group(1) if found else "?"
    if f"git {sub}" not in message:
        message = f"git {sub}: {message}"
    return f"{cmd}: {message}"


def load_json(path: Path) -> Any:
    return json.loads(path.read_text(encoding="utf-8"))


def _holding_tree(path: Path) -> Path:
    """The top level of the work tree that holds ``path``, which need not exist yet.

    ``SessionError`` when no work tree holds it: a write outside every repository belongs to no
    run, so it is refused like any other write without the lock.
    """
    from .session import SessionError
    from .verify import toplevel

    probe = Path(os.path.abspath(path))
    while not probe.is_dir() and probe != probe.parent:
        probe = probe.parent
    top = toplevel(probe)
    if top is None:
        raise SessionError(f"{path} is not inside a git work tree, so no run lock covers it")
    return top


def _run_checked(cmd: str, repo: Path, run_dir: Path, base: str | None = None) -> bool:
    """True when ``run_dir`` holds ``repo``'s run lock and HEAD is on its branch (D79).

    Otherwise one stderr line and False: the caller exits 2 before it touches the target.
    """
    from .gitrun import GitError
    from .session import SessionError, check_run

    try:
        check_run(repo, run_dir, base)
    except (SessionError, GitError, OSError) as exc:
        sys.stderr.write(git_failure(cmd, exc) + "\n")
        return False
    return True


def _cmd_inventory(args: argparse.Namespace) -> int:
    from .gitrun import GitError
    from .inventory import build_inventory

    try:
        inventory = build_inventory(args.repo)
    except (NotADirectoryError, GitError) as exc:
        print(git_failure("inventory", exc), file=sys.stderr)
        return 2
    emit(inventory, args.out)
    return 0


def _register_inventory(sub: Any) -> None:
    p = sub.add_parser("inventory", help="list files, languages, skip reasons, entry points")
    p.add_argument("repo", type=Path)
    p.add_argument("--out", type=Path)
    p.set_defaults(func=_cmd_inventory)


def _cmd_modules(args: argparse.Namespace) -> int:
    from .modules import propose_modules

    emit(propose_modules(load_json(args.inventory)), args.out)
    return 0


def _register_modules(sub: Any) -> None:
    p = sub.add_parser("modules", help="propose module boundaries from an inventory")
    p.add_argument("inventory", type=Path)
    p.add_argument("--out", type=Path)
    p.set_defaults(func=_cmd_modules)


def _cmd_verify(args: argparse.Namespace) -> int:
    import subprocess

    from .gitrun import GitError
    from .verify import changed_files, verify_files

    if args.changed:
        if not args.before.strip():
            sys.stderr.write("verify: --before is empty (an unset variable?)\n")
            return 2
        try:
            files = changed_files(args.repo, args.before)
        except (NotADirectoryError, GitError) as exc:
            sys.stderr.write(git_failure("verify", exc) + "\n")
            return 2
        except subprocess.CalledProcessError as exc:
            err = (exc.stderr or b"").decode("utf-8", "replace").strip()
            sys.stderr.write(f"verify: cannot list changes against {args.before!r}: {err}\n")
            return 2
    elif args.files:
        files = list(args.files)
    else:
        sys.stderr.write("verify: give FILE paths or --changed\n")
        return 2
    try:
        # One attribute check for every file (verify_files); a problem fails them all (D74).
        results = [r.to_dict() for r in verify_files(args.repo, files, args.before)]
    except GitError as exc:  # a timed-out or failed git proves nothing: no verdict at all (D74)
        sys.stderr.write(git_failure("verify", exc) + "\n")
        return 2
    emit(results)
    return 0 if all(r["ok"] for r in results) else 1


def _register_verify(sub: Any) -> None:
    p = sub.add_parser("verify", help="prove files changed only in comments")
    p.add_argument("--repo", type=Path, required=True)
    p.add_argument("--before", default="HEAD", help="base git ref (default HEAD)")
    p.add_argument(
        "--changed", action="store_true", help="verify every changed or untracked file but docs"
    )
    p.add_argument("files", nargs="*")
    p.set_defaults(func=_cmd_verify)


def _cmd_assemble(args: argparse.Namespace) -> int:
    from .build import assemble_model, read_object
    from .gitrun import GitError
    from .schema import validate

    if not args.repo.is_dir():
        sys.stderr.write(f"assemble: {args.repo} is not a directory\n")
        return 2
    try:
        base = read_object(args.base_model) if args.base_model else None
        model, notes = assemble_model(args.run_dir, args.repo, base_model=base)
        emit(model, args.run_dir / "model.json")
        emit(notes, args.run_dir / "file-notes.json")
    except (OSError, ValueError, GitError) as exc:
        sys.stderr.write(git_failure("assemble", exc) + "\n")
        return 2
    errors = validate(model)
    for err in errors:
        sys.stderr.write(err + "\n")
    return 1 if errors else 0


def _register_assemble(sub: Any) -> None:
    p = sub.add_parser("assemble", help="join module records + system sections into model.json")
    p.add_argument("--run-dir", type=Path, required=True)
    p.add_argument("--repo", type=Path, required=True)
    p.add_argument("--base-model", type=Path)
    p.set_defaults(func=_cmd_assemble)


def _cmd_build(args: argparse.Namespace) -> int:
    from .build import (
        TEMPLATE_DIR,
        ensure_installable,
        install_template,
        read_json,
        write_explorer_data,
    )
    from .gitrun import GitError
    from .manifest import record_manifest
    from .schema import validate
    from .verify import toplevel

    try:
        model = read_json(args.model)
    except (OSError, ValueError) as exc:
        sys.stderr.write(git_failure("build", exc) + "\n")
        return 2
    errors = validate(model)
    if errors:
        for err in errors:
            sys.stderr.write(err + "\n")
        return 1
    if args.validate_only:
        return 0
    if args.run_dir is None:
        sys.stderr.write("build: --run-dir is required unless --validate-only\n")
        return 2
    # The model is only read up to here; from now on the build writes into the target. The lock
    # is checked on the work tree that holds --explorer-dir, and --repo must be that work tree.
    try:
        holder = _holding_tree(args.explorer_dir)
        if args.repo is not None and not os.path.samefile(holder, args.repo):
            raise ValueError(
                f"--repo must be the top level of a git work tree holding --explorer-dir: "
                f"{args.repo} is not {holder}"
            )
    except (OSError, ValueError, GitError) as exc:
        sys.stderr.write(git_failure("build", exc) + "\n")
        return 2
    if not _run_checked("build", holder, args.run_dir):
        return 2
    try:
        # Before any write, with or without --template: data written into a directory the
        # skill did not make would turn its marker valid (see build.ensure_installable).
        ensure_installable(args.template or TEMPLATE_DIR, args.explorer_dir)
        manifest = None
        if args.repo is not None:
            top = toplevel(args.repo)
            if top is None or not os.path.samefile(top, args.repo):
                raise ValueError(f"--repo must be the top level of a git work tree: {args.repo}")
            # Recorded before anything is written: a source_commit that is not a commit here
            # writes nothing.
            manifest = record_manifest(top, str(model["meta"]["source_commit"]))
        if args.template:
            install_template(args.template, args.explorer_dir)
        state = write_explorer_data(model, args.explorer_dir / "data", manifest)
    except (OSError, ValueError, GitError) as exc:
        sys.stderr.write(git_failure("build", exc) + "\n")
        return 2
    emit(state)
    return 0


def _register_build(sub: Any) -> None:
    p = sub.add_parser("build", help="validate a model and write explorer data")
    p.add_argument("--model", type=Path, required=True)
    p.add_argument("--explorer-dir", type=Path, required=True)
    p.add_argument("--template", type=Path)
    p.add_argument(
        "--repo",
        type=Path,
        help="top level of the git work tree: also write data/manifest.json, the blob ids of "
        "every file at meta.source_commit, so --update survives a squash merge",
    )
    p.add_argument("--validate-only", action="store_true")
    p.add_argument(
        "--run-dir",
        type=_run_dir_arg,
        help="the run holding the lock (begin); required unless --validate-only",
    )
    p.set_defaults(func=_cmd_build)


def _vouched_manifest(path: Path) -> dict[str, Any]:
    """The manifest at ``path``, only as the ``state.json`` beside it vouches for it.

    The same rule as ``changes`` (``manifest.load_manifest``): a manifest file on its own proves
    nothing, since anyone can write one. ``ValueError`` for another file name, a missing or
    unreadable ``state.json``, a state without ``manifest_hash``, or a manifest it does not match.
    """
    from .manifest import MANIFEST_FILE, load_manifest

    if path.name != MANIFEST_FILE:
        raise ValueError(
            f"--manifest must be the {MANIFEST_FILE} beside the state.json that vouches for it "
            f"(explorer/data/{MANIFEST_FILE}), not {path}"
        )
    state = _load_input(path.parent / "state.json")
    manifest = load_manifest(path.parent, state) if isinstance(state, dict) else None
    if manifest is None:
        raise ValueError(f"{path.parent / 'state.json'} vouches for no manifest")
    return manifest


def _cmd_remap(args: argparse.Namespace) -> int:
    from .gitrun import GitError
    from .remap import RemapError, remap_model, write_model

    try:
        model = json.loads(args.model.read_text(encoding="utf-8"))
    except (OSError, UnicodeDecodeError, json.JSONDecodeError) as exc:
        sys.stderr.write(f"remap: {args.model}: {exc}\n")
        return 2
    try:
        manifest = _vouched_manifest(args.manifest) if args.manifest else None
    except (ValueError, OSError) as exc:
        sys.stderr.write(git_failure("remap", exc) + "\n")
        return 2
    try:
        remapped, warnings = remap_model(model, args.repo, args.to, manifest)
        write_model(args.model, remapped)
    except (OSError, RemapError, GitError) as exc:
        sys.stderr.write(git_failure("remap", exc) + "\n")
        return 2
    emit({"warnings": warnings})
    return 0


def _register_remap(sub: Any) -> None:
    p = sub.add_parser("remap", help="move model line numbers to a newer commit")
    p.add_argument("--model", type=Path, required=True, help="model.json, rewritten in place")
    p.add_argument("--repo", type=Path, required=True)
    p.add_argument("--to", default="HEAD", help="commit the line numbers should refer to")
    p.add_argument(
        "--manifest",
        type=Path,
        help="explorer/data/manifest.json built with this model, vouched for by the state.json "
        "beside it: read the old files by blob id, so a source_commit a squash merge removed "
        "still maps",
    )
    p.set_defaults(func=_cmd_remap)


def _cmd_upsert_section(args: argparse.Namespace) -> int:
    from .docs import upsert_file
    from .gitrun import GitError

    try:
        repo = args.repo if args.repo is not None else _holding_tree(args.file)
    except (OSError, ValueError, GitError) as exc:  # SessionError is a ValueError
        sys.stderr.write(git_failure("upsert-section", exc) + "\n")
        return 2
    if not _run_checked("upsert-section", repo, args.run_dir):
        return 2
    try:
        body = args.content_file.read_text(encoding="utf-8")
        upsert_file(args.file, args.section, body, args.repo)
    except (OSError, ValueError, GitError) as exc:
        sys.stderr.write(git_failure("upsert-section", exc) + "\n")
        return 2
    return 0


def _register_upsert_section(sub: Any) -> None:
    p = sub.add_parser("upsert-section", help="write a generated section between markers")
    p.add_argument("--file", type=Path, required=True)
    p.add_argument("--section", required=True)
    p.add_argument("--content-file", type=Path, required=True)
    p.add_argument(
        "--repo",
        type=Path,
        help="top level of the git work tree the file must resolve into "
        "(default: the work tree that holds --file)",
    )
    p.add_argument("--run-dir", type=_run_dir_arg, required=True, help=_RUN_DIR_HELP)
    p.set_defaults(func=_cmd_upsert_section)


def _load_input(path: Path) -> Any:
    """``load_json`` with the file named in the error: a parse error does not say which file."""
    try:
        return load_json(path)
    except ValueError as exc:
        raise ValueError(f"{path}: {exc}") from exc


def _cmd_changes(args: argparse.Namespace) -> int:
    from .changes import compute_changes, work_tree
    from .gitrun import GitError
    from .inventory import OUTPUT_DIR
    from .manifest import load_manifest

    data = (args.explorer_dir or args.repo / OUTPUT_DIR) / "data"
    try:
        # First: a --repo that is not the top level has no explorer/data of its own, and "no such
        # file" would hide the real mistake.
        work_tree(args.repo)
        state = _load_input(data / "state.json")
        model = _load_input(data / "model.json")
        manifest = load_manifest(data, state) if isinstance(state, dict) else None
        result = compute_changes(args.repo, state, model, manifest)
    except (ValueError, OSError, GitError) as exc:
        sys.stderr.write(git_failure("changes", exc) + "\n")
        return 2
    emit(result)
    return 0


def _register_changes(sub: Any) -> None:
    p = sub.add_parser("changes", help="modules affected since the docs were built")
    p.add_argument("--repo", type=Path, required=True, help="top level of the git work tree")
    p.add_argument(
        "--explorer-dir",
        type=Path,
        help="holds data/state.json, data/model.json and data/manifest.json (REPO/explorer)",
    )
    p.set_defaults(func=_cmd_changes)


def _repo_arg(value: str) -> Path:
    """``--repo`` for commands that write: an empty value (an unset variable) is an error."""
    if not value.strip():
        raise argparse.ArgumentTypeError("--repo is empty (an unset variable?)")
    return Path(value)


#: ``--run-dir`` on the subcommands that write into the target (D79).
_RUN_DIR_HELP = (
    "the run holding the lock (begin): refused, exit 2, unless it holds the lock and HEAD is on "
    "the run branch"
)


def _run_dir_arg(value: str) -> Path:
    """``--run-dir`` and ``--take-over``: an empty value would name the current directory."""
    if not value.strip():
        raise argparse.ArgumentTypeError("the run directory is empty (an unset variable?)")
    return Path(value)


def _cmd_commit(args: argparse.Namespace) -> int:
    from .commit import GitError, InputError, commit_paths

    # Before commit_paths reads or stages anything: the index is not touched for a run that does
    # not hold the lock or a HEAD that left the run branch.
    if not _run_checked("commit", args.repo, args.run_dir):
        return 2
    try:
        outcome = commit_paths(
            args.repo,
            list(args.files),
            list(args.message),
            None if args.no_content_check else args.verify_against,
            skip_hooks=args.skip_hooks,
        )
    except InputError as exc:
        sys.stderr.write(git_failure("commit", exc) + "\n")
        return 2
    except GitError as exc:
        detail = f"{git_failure('commit', exc)[len('commit: ') :]}; nothing was committed"
        sys.stderr.write(f"commit: error: {detail}\n")
        emit({"status": "error", "detail": detail})
        return 2
    except Exception as exc:
        # ``commit_paths`` turns every failure after ``git commit`` ran into a ``stop`` outcome,
        # so an exception that reaches here was raised before the commit: nothing was committed.
        detail = f"{type(exc).__name__}: {exc}; nothing was committed"
        sys.stderr.write(f"commit: error: {detail}\n")
        emit({"status": "error", "detail": detail})
        return 2
    emit(outcome.to_dict())
    if outcome.exit_code:
        sys.stderr.write(f"commit: {outcome.status}: {outcome.detail}\n")
    return outcome.exit_code


def _register_commit(sub: Any) -> None:
    p = sub.add_parser("commit", help="commit exactly the listed paths and prove the commit")
    p.add_argument("--repo", type=_repo_arg, required=True, help="top level of the git work tree")
    mode = p.add_mutually_exclusive_group(required=True)
    mode.add_argument(
        "--verify-against", metavar="REF", help="every changed path must be comment-only vs REF"
    )
    mode.add_argument(
        "--no-content-check", action="store_true", help="skip the comment-only check (docs)"
    )
    p.add_argument(
        "--message",
        "-m",
        action="append",
        required=True,
        help="commit message; repeat for more paragraphs (subject first)",
    )
    p.add_argument(
        "--skip-hooks", action="store_true", help="pass --no-verify to git commit (user's choice)"
    )
    p.add_argument("--run-dir", type=_run_dir_arg, required=True, help=_RUN_DIR_HELP)
    p.add_argument("files", nargs="*", metavar="FILE", help="paths relative to --repo")
    p.set_defaults(func=_cmd_commit)


def _cmd_backstop(args: argparse.Namespace) -> int:
    from .commit import GitError, InputError, backstop

    if not _run_checked("backstop", args.repo, args.run_dir, args.base):
        return 2
    try:
        result = backstop(args.repo, args.base)
    except (InputError, GitError, OSError) as exc:
        sys.stderr.write(git_failure("backstop", exc) + "\n")
        return 2
    emit(result)
    return 0 if result["ok"] else 1


def _register_backstop(sub: Any) -> None:
    p = sub.add_parser("backstop", help="verify the whole branch against its base, tree clean")
    p.add_argument("--repo", type=_repo_arg, required=True, help="top level of the git work tree")
    p.add_argument(
        "--base",
        required=True,
        help="the commit the branch started from: exactly the lock's base (RUN_DIR/base.txt)",
    )
    p.add_argument("--run-dir", type=_run_dir_arg, required=True, help=_RUN_DIR_HELP)
    p.set_defaults(func=_cmd_backstop)


def _cmd_explorer_status(args: argparse.Namespace) -> int:
    from .build import (
        DATA_DIR,
        RUN_REPORT_FILE,
        TEMPLATE_DIR,
        explorer_output,
        foreign_files,
        is_our_explorer,
        read_marker,
    )
    from .commit import GitError, left_out, rule_in_place, tracked_paths
    from .inventory import OUTPUT_DIR
    from .manifest import MANIFEST_FILE
    from .verify import toplevel

    top = toplevel(args.repo)
    if top is None or top.resolve() != args.repo.resolve():
        sys.stderr.write(f"explorer-status: not the top level of a git work tree: {args.repo}\n")
        return 2
    explorer = top / OUTPUT_DIR
    foreign = foreign_files(TEMPLATE_DIR, explorer)
    # "absent" covers a directory build would accept but that is not (yet) ours: an empty one,
    # what moving files aside leaves, or an install that stopped before data/ was written.
    if foreign:
        status = "foreign"
    elif os.path.lexists(explorer) and is_our_explorer(explorer):
        status = "ours"
    else:
        status = "absent"
    # Ask git before the gate: a rule such as ``data/`` would keep the build's own files out of
    # the commit, and ``git add`` would not say so. Exists or not, git answers for the path.
    outputs = explorer_output(TEMPLATE_DIR)
    try:
        ignored = left_out(top, outputs)
        tracked = sorted(tracked_paths(top, outputs))
    except GitError as exc:
        sys.stderr.write(git_failure("explorer-status", exc) + "\n")
        return 2
    # What HEAD holds of the build's output. Holding some but not all (the app without its data,
    # because a rule skipped it) is an explorer that opens empty on a fresh clone. The run report
    # is written last and nothing needs it, so it does not count; neither does the manifest, which
    # an explorer built before manifests lacks and still opens with.
    required = set(outputs) - {
        f"{OUTPUT_DIR}/{DATA_DIR}/{name}" for name in (RUN_REPORT_FILE, MANIFEST_FILE)
    }
    incomplete = sorted(required - set(tracked)) if required & set(tracked) else []
    recorded = read_marker(explorer)
    emit(
        {
            "explorer": status,
            "foreign_files": foreign,
            "ignored": sorted(ignored),
            "ignored_by": sorted(set(ignored.values())),
            "tracked": tracked,
            "incomplete": incomplete,
            "kept_local": None
            if recorded is None
            else {"rules": recorded, "gone": [r for r in recorded if not rule_in_place(top, r)]},
        }
    )
    return 0


def _register_explorer_status(sub: Any) -> None:
    p = sub.add_parser(
        "explorer-status",
        help="is REPO/explorer ours (a build made it), foreign, or absent (build may write it)",
    )
    p.add_argument("--repo", type=_repo_arg, required=True, help="top level of the git work tree")
    p.set_defaults(func=_cmd_explorer_status)


def _cmd_keep_local(args: argparse.Namespace) -> int:
    from .build import (
        LOCAL_MARKER,
        TEMPLATE_DIR,
        explorer_output,
        foreign_files,
        read_marker,
        write_marker,
    )
    from .commit import GitError, left_out
    from .inventory import OUTPUT_DIR
    from .verify import toplevel

    if not _run_checked("keep-local", args.repo, args.run_dir):
        return 2
    top = toplevel(args.repo)
    if top is None or top.resolve() != args.repo.resolve():
        sys.stderr.write(f"keep-local: not the top level of a git work tree: {args.repo}\n")
        return 2
    explorer = top / OUTPUT_DIR
    if explorer.is_symlink() or not explorer.is_dir():
        sys.stderr.write(f"keep-local: no explorer to keep local: {explorer} is not a directory\n")
        return 2
    kept = read_marker(explorer)
    if kept is not None:
        # Looking again would only see the marker's own ``*``, so the rules it recorded stand.
        emit({"written": False, "rules": kept})
        return 0
    if os.path.lexists(explorer / LOCAL_MARKER):
        sys.stderr.write(
            f"keep-local: {explorer / LOCAL_MARKER} exists and is not the file keep-local writes: "
            "move it aside, then run again\n"
        )
        return 2
    foreign = foreign_files(TEMPLATE_DIR, explorer)
    if foreign:
        sys.stderr.write(
            f"keep-local: {explorer} holds what a build does not write: {', '.join(foreign)}\n"
        )
        return 2
    try:
        rules = sorted(set(left_out(top, explorer_output(TEMPLATE_DIR)).values()))
        if not rules:
            sys.stderr.write(
                "keep-local: nothing to keep local: no ignore rule keeps the explorer out of git\n"
            )
            return 2
        write_marker(explorer, rules)
    except (GitError, OSError) as exc:
        sys.stderr.write(git_failure("keep-local", exc) + "\n")
        return 2
    emit({"written": True, "rules": rules})
    return 0


def _register_keep_local(sub: Any) -> None:
    p = sub.add_parser(
        "keep-local",
        help="write explorer/.gitignore so a kept-local explorer leaves the tree clean",
    )
    p.add_argument("--repo", type=_repo_arg, required=True, help="top level of the git work tree")
    p.add_argument("--run-dir", type=_run_dir_arg, required=True, help=_RUN_DIR_HELP)
    p.set_defaults(func=_cmd_keep_local)


def _cmd_traps(args: argparse.Namespace) -> int:
    from .commit import GitError, InputError
    from .traps import Skipped, harvest_traps

    skipped: list[Skipped] = []
    try:
        found = harvest_traps(args.repo, args.before, skipped)
    except (InputError, GitError, OSError) as exc:
        sys.stderr.write(git_failure("traps", exc) + "\n")
        return 2
    # stdout stays a plain list of traps, so a skipped file is said on stderr only.
    for item in skipped:
        sys.stderr.write(
            f"traps: skipped {item.path}: {item.size} bytes is over the {item.limit}-byte limit, "
            "not read\n"
        )
    emit([trap.to_dict() for trap in found], args.out)
    return 0


def _register_traps(sub: Any) -> None:
    p = sub.add_parser(
        "traps",
        help="list the Traps: labels in comments (those the branch added, or all of them)",
        description=(
            "List the Traps: labels in comments, as a JSON list of {path, line, text}. "
            "With --before, only the labels on lines added since that commit. "
            "Without --before, every Traps: comment in the tracked, non-exempt files of the work "
            "tree, the owner's included. "
            "A trap's text is cut at 2000 characters and ends in ' ...'. "
            "A file over the size limit is not read: its path and size are written to stderr, "
            "one line per file, and stdout stays the JSON list."
        ),
    )
    p.add_argument("--repo", type=_repo_arg, required=True, help="top level of the git work tree")
    p.add_argument(
        "--before",
        help="the commit the branch started from; an empty value is an error, not 'no base'",
    )
    p.add_argument("--out", type=Path, help="write the JSON list here instead of stdout")
    p.set_defaults(func=_cmd_traps)


def _cmd_typescript_check(args: argparse.Namespace) -> int:
    from .verify import typescript_available

    emit({"typescript_available": typescript_available(args.repo)})
    return 0


def _register_typescript_check(sub: Any) -> None:
    p = sub.add_parser(
        "typescript-check",
        help="say whether the TypeScript printer the JS/TS verifier needs can run",
    )
    p.add_argument("--repo", type=Path, required=True, help="top level of the git work tree")
    p.set_defaults(func=_cmd_typescript_check)


def _cmd_begin(args: argparse.Namespace) -> int:
    from .gitrun import GitError
    from .session import SessionError, begin

    try:
        record = begin(args.repo, args.run_dir, args.branch, args.take_over)
    except (SessionError, GitError, OSError) as exc:
        sys.stderr.write(git_failure("begin", exc) + "\n")
        return 2
    emit(record)
    return 0


def _keys(names: Sequence[str]) -> str:
    """A key set as the help text prints it: ``{"a", "b"}``, from the module's own constant."""
    return "{" + ", ".join(f'"{name}"' for name in names) + "}"


def _register_begin(sub: Any) -> None:
    from .session import BEGIN_KEYS

    p = sub.add_parser(
        "begin",
        help="take the run lock, record the base, create the run branch with hooks off",
        description=(
            "Refuses (exit 2) unless the work tree is clean, the branch is absent and no run "
            "holds the lock (<git common dir>/document-repo.lock). Writes RUN_DIR/base.txt and "
            f"creates the branch with no git hook run. Prints {_keys(BEGIN_KEYS)}."
        ),
    )
    p.add_argument("--repo", type=_repo_arg, required=True, help="top level of the git work tree")
    p.add_argument("--run-dir", type=_run_dir_arg, required=True, help="this run's directory")
    p.add_argument("--branch", required=True, help="the run branch to create")
    p.add_argument(
        "--take-over",
        type=_run_dir_arg,
        metavar="OLD_RUN_DIR",
        help="replace the lock that run holds (only one created on this host)",
    )
    p.set_defaults(func=_cmd_begin)


def _cmd_end(args: argparse.Namespace) -> int:
    from .gitrun import GitError
    from .session import SessionError, end

    try:
        record = end(args.repo, args.run_dir, abort=args.abort)
    except (SessionError, GitError, OSError) as exc:
        sys.stderr.write(git_failure("end", exc) + "\n")
        return 2
    emit(record)
    return 0


def _register_end(sub: Any) -> None:
    from .session import END_KEYS

    p = sub.add_parser(
        "end",
        help="release the run lock; --abort also switches back and deletes an empty run branch",
        description=(
            "Refuses (exit 2) unless the lock belongs to RUN_DIR. --abort switches back to the "
            "branch the run began on, with no git hook run, and deletes the run branch; it "
            "refuses, keeping branch and lock, when the branch has commits beyond the base or "
            f"the work tree is not clean. Prints {_keys(END_KEYS)}."
        ),
    )
    p.add_argument("--repo", type=_repo_arg, required=True, help="top level of the git work tree")
    p.add_argument("--run-dir", type=_run_dir_arg, required=True, help="the run holding the lock")
    p.add_argument(
        "--abort", action="store_true", help="undo begin: switch back, delete the run branch"
    )
    p.set_defaults(func=_cmd_end)


def _cmd_restore(args: argparse.Namespace) -> int:
    from .gitrun import GitError
    from .session import SessionError, restore

    if not _run_checked("restore", args.repo, args.run_dir):
        return 2
    try:
        record = restore(args.repo, args.paths, args.source, args.staged)
    except (SessionError, GitError, OSError) as exc:
        sys.stderr.write(git_failure("restore", exc) + "\n")
        return 2
    emit(record)
    return 0


def _register_restore(sub: Any) -> None:
    from .session import RESTORE_KEYS

    p = sub.add_parser(
        "restore",
        help="reset paths to a commit (index and work tree, or the index only) with hooks off",
        description=(
            "git restore --source=REF --staged [--worktree] with no git hook run, so a "
            "post-checkout or post-index-change hook the target commits cannot run. REF must be "
            "HEAD or an ancestor of it. Paths are literal; '.' is the whole tree. Refuses (exit "
            "2) unless RUN_DIR holds the lock and HEAD is on its branch. "
            f"Prints {_keys(RESTORE_KEYS)}."
        ),
    )
    p.add_argument("--repo", type=_repo_arg, required=True, help="top level of the git work tree")
    p.add_argument("--run-dir", type=_run_dir_arg, required=True, help=_RUN_DIR_HELP)
    p.add_argument(
        "--source", default="HEAD", metavar="REF", help="HEAD (the default) or an ancestor of it"
    )
    p.add_argument(
        "--staged", action="store_true", help="reset the index only; the work tree keeps its bytes"
    )
    p.add_argument("paths", nargs="+", metavar="PATH", help="paths relative to --repo")
    p.set_defaults(func=_cmd_restore)


def version_info() -> dict[str, Any]:
    """What ``--version`` prints: the tool, the plugin build it ships in, and its contract."""
    return {"tool": "document_repo", "version": __version__, "contract": CONTRACT_VERSION}


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="document_repo", description="Helpers for the document-repo skill."
    )
    parser.add_argument(
        "--version",
        action="store_true",
        help='print {"tool", "version", "contract"} as JSON and exit',
    )
    parser.add_argument(
        "--expect-contract",
        type=int,
        metavar="N",
        help=f"exit 3 unless this tool's contract version is N (it is {CONTRACT_VERSION})",
    )
    sub = parser.add_subparsers(dest="cmd", metavar="<command>")
    # SUBCOMMANDS — each later task adds one `_register_<name>(sub)` call here, in task order.
    _register_inventory(sub)
    _register_modules(sub)
    _register_verify(sub)
    _register_assemble(sub)
    _register_build(sub)
    _register_remap(sub)
    _register_upsert_section(sub)
    _register_changes(sub)
    _register_commit(sub)
    _register_backstop(sub)
    _register_explorer_status(sub)
    _register_keep_local(sub)
    _register_traps(sub)
    _register_typescript_check(sub)
    _register_begin(sub)
    _register_end(sub)
    _register_restore(sub)
    return parser


def main(argv: Sequence[str] | None = None) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)
    expected = getattr(args, "expect_contract", None)
    if expected is not None and expected != CONTRACT_VERSION:
        # Checked before anything runs: a skill text written for another contract would misread
        # this tool's output, so nothing it asks for is done.
        sys.stderr.write(
            f"document_repo: contract skew: the skill text expects tool contract "
            f"{expected}, this tool ({__version__}) has {CONTRACT_VERSION}. "
            "Run /reload-plugins (or restart) so the skill and the tool come from one version\n"
        )
        return 3
    if getattr(args, "version", False):
        emit(version_info())
        return 0
    if not getattr(args, "func", None):
        parser.print_help(sys.stderr)
        return 2
    from .gitrun import GitError

    try:
        return int(args.func(args))
    except GitError as exc:  # a handler that did not catch it: still one line and exit 2
        sys.stderr.write(
            git_failure(str(getattr(args, "cmd", None) or "document_repo"), exc) + "\n"
        )
        return 2
