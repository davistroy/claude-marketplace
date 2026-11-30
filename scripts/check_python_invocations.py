#!/usr/bin/env python3
"""Fail the build when plugin text runs Python in a way the current directory can hijack.

ADR-0013 / LAB_NOTEBOOK E074-E076 (A30). ``python -m x``, ``python -c ...``, ``python - <<EOF``
and ``python script.py`` put a directory the skill does not own on ``sys.path``, ahead of the
standard library: for ``-m``, ``-c`` and stdin it is the current directory, which is usually the
user's or a target repository. A ``json.py`` or a package of the tool's name there runs in place
of the real code. ``-I`` (isolated mode) keeps the current directory, the script's directory,
``PYTHONPATH`` and the user site off the path. So every Python a skill, agent, reference or
command runs on this machine must carry ``-I`` among its leading flags, and bundled tools start
through ``python3 -I -S <tool>/run.py``. ``PYTHONPATH=`` is forbidden outright: under ``-I`` it
does nothing, so a line that sets it is a line that relies on the old, hijackable form.

What is scanned: ``plugins/*/skills/**/*.md``, ``plugins/*/agents/*.md``,
``plugins/*/references/**/*.md`` and ``plugins/*/commands/*.md``, minus ``archive/``
directories (history, not instructions). Frontmatter and fenced ``python`` blocks (Python
source, not shell) are skipped.

What counts as an invocation: ``python``, ``python3`` or ``python3.N`` (optionally with a path in
front) in command position, followed by at least one argument. Command position is the start of
a fenced-code line, the start of an inline code span or ``!`` injection, or right after ``|``,
``;``, ``&&``, ``||``, ``(``, ``$(``, an ``ENV=value`` prefix, or a wrapper such as ``exec``,
``env``, ``time``, ``sudo``, ``xargs``, ``then`` or ``do``. Prose such as ``python-docx``,
``Python 3.10+`` or "parse it with python3 where needed" is not in command position.
``python3 --version`` and ``--help`` run no code and pass.

Remote commands are out of scope: their current directory is not the user's, and ``-I`` would
hide the remote user-site packages they rely on. A line whose command before the ``python``
contains ``ssh``, ``docker exec``, ``docker run`` or ``kubectl exec`` is skipped. Commands that run
remotely without saying so on the same line (a list headed "SSH commands") are listed in
``ALLOWED`` with the exact line text and a reason, so any edit to such a line makes it fail again
until it is reviewed. An ``ALLOWED`` entry that matches nothing is itself an error.

Usage:
    python3 scripts/check_python_invocations.py                 # scan the plugin tree
    python3 scripts/check_python_invocations.py FILE [FILE...]  # scan only these files
    python3 scripts/check_python_invocations.py --root DIR      # scan another tree (tests)

Exit codes:
    0 - every invocation is isolated
    1 - at least one violation (or a stale ALLOWED entry)
"""

from __future__ import annotations

import argparse
import re
import sys
from dataclasses import dataclass
from pathlib import Path

GLOBS = (
    "plugins/*/skills/**/*.md",
    "plugins/*/agents/*.md",
    "plugins/*/references/**/*.md",
    "plugins/*/commands/*.md",
)

#: (path relative to the root, exact text the line contains, why it may stay as it is).
ALLOWED: tuple[tuple[str, str, str], ...] = (
    (
        "plugins/personal-plugin/skills/jetson-recon/SKILL.md",
        "10. Slots: `curl -s http://localhost:8080/slots | python3 -c",
        "Check 5 'SSH commands': runs on the Jetson over ssh, in the remote home directory",
    ),
    (
        "plugins/personal-plugin/skills/jetson-audit/SKILL.md",
        '  python3 -c \'import sys,json; r=json.load(sys.stdin); u=r.get("usage",{});',
        "Check 4 block runs on the Jetson over ssh (allowed-tools grants only ssh and curl)",
    ),
    (
        "plugins/personal-plugin/skills/jetson-audit/SKILL.md",
        "curl -s http://localhost:8080/slots 2>/dev/null | python3 -c 'import sys,json;",
        "Check 4 block runs on the Jetson over ssh (allowed-tools grants only ssh and curl)",
    ),
    (
        "plugins/personal-plugin/skills/wiki/SKILL.md",
        "run `python3 tools/lint.py` (and its documented flags)",
        "runs the wiki repository's own lint tool by design; -I would drop the script's "
        "directory from sys.path and break its sibling imports, and repository code runs "
        "either way",
    ),
)

_FENCE = re.compile(r"^\s*(`{3,}|~{3,})\s*([\w+-]*)")
_PYTHON_FENCES = {"python", "py", "python3", "pycon"}
_CMD = re.compile(r"(?<![\w.$/-])(?:[\w.~${}-]*/)*python(?:3(?:\.\d+)?)?(?=[ \t]|$)")
_COMMAND_POSITION = re.compile(
    r"(?:^|[|;&(`]|\$\(|\b(?:then|do|else|exec|time|nohup|sudo|env|xargs|command)"
    r"|\b[A-Z_][A-Z0-9_]*=\S*)\s*$"
)
_REMOTE = re.compile(r"\bssh\b|\bdocker\s+(?:exec|run)\b|\bkubectl\s+exec\b")
_STOP_TOKENS = ("|", ";", "&", ")", ">", "<")
_NO_CODE = {"--version", "-V", "--help", "-h"}


@dataclass(frozen=True)
class Finding:
    path: str
    line: int
    message: str
    text: str

    def __str__(self) -> str:
        return f"{self.path}:{self.line}: {self.message}: {self.text.strip()}"


def _isolated(args: list[str]) -> bool | None:
    """True when ``-I`` is among the leading flags, None when the call runs no code."""
    if args and args[0] in _NO_CODE:
        return None
    skip = False
    for tok in args:
        if skip:
            skip = False
            continue
        if not tok.startswith("-") or tok in ("-", "-m", "-c"):
            return False
        if re.fullmatch(r"-[A-Za-z]*I[A-Za-z]*", tok):
            return True
        if tok in ("-W", "-X"):
            skip = True
        elif re.fullmatch(r"-[A-Za-z]*[mc]", tok):  # a cluster ending in -m / -c
            return False
    return False


def _arguments(rest: str) -> list[str]:
    args = []
    for tok in rest.split():
        if tok.startswith(_STOP_TOKENS):
            break
        args.append(tok)
    return args


def _logical_lines(lines: list[str]) -> list[tuple[int, str, bool, str]]:
    """(line number, text with continuations joined, in_fence, fence language), skipping
    frontmatter and fenced Python source."""
    out = []
    start = 0
    if lines and lines[0].strip() == "---":
        for i in range(1, len(lines)):
            if lines[i].strip() == "---":
                start = i + 1
                break
    fence: str | None = None
    lang = ""
    i = start
    while i < len(lines):
        line = lines[i]
        m = _FENCE.match(line)
        if m:
            if fence is None:
                fence, lang = m.group(1), m.group(2).lower()
            elif line.strip().startswith(fence[0] * len(fence)):
                fence, lang = None, ""
            i += 1
            continue
        number = i + 1
        joined = line
        while fence is not None and joined.rstrip().endswith("\\") and i + 1 < len(lines):
            i += 1
            joined = joined.rstrip()[:-1] + " " + lines[i]
        if not (fence is not None and lang in _PYTHON_FENCES):
            out.append((number, joined, fence is not None, lang))
        i += 1
    return out


def scan_text(rel: str, text: str) -> list[Finding]:
    findings = []
    for number, line, in_fence, _lang in _logical_lines(text.splitlines()):
        if "PYTHONPATH=" in line:
            findings.append(Finding(rel, number, "PYTHONPATH= (start the tool via run.py)", line))
            continue
        for m in _CMD.finditer(line):
            prefix = line[: m.start()]
            if not _COMMAND_POSITION.search(prefix):
                continue
            if not in_fence and "`" not in prefix:
                continue  # prose outside any code span
            if _REMOTE.search(prefix):
                continue
            rest = line[m.end() :]
            if not in_fence:
                rest = rest.split("`", 1)[0]
            args = _arguments(rest)
            if not args:
                continue
            if _isolated(args) is False:
                findings.append(
                    Finding(rel, number, f"{m.group(0)} without -I among its leading flags", line)
                )
    return findings


def _files(root: Path, explicit: list[str]) -> list[Path]:
    if explicit:
        return [Path(p) for p in explicit]
    found: set[Path] = set()
    for pattern in GLOBS:
        found.update(p for p in root.glob(pattern) if "archive" not in p.relative_to(root).parts)
    return sorted(found)


def check(root: Path, explicit: list[str] | None = None) -> list[str]:
    """Return the error lines; empty means clean."""
    errors: list[str] = []
    used: set[int] = set()
    for path in _files(root, explicit or []):
        try:
            rel = path.resolve().relative_to(root.resolve()).as_posix()
        except ValueError:
            rel = path.as_posix()
        for finding in scan_text(rel, path.read_text(encoding="utf-8")):
            hit = next(
                (
                    n
                    for n, (p, snippet, _why) in enumerate(ALLOWED)
                    if p == finding.path and snippet in finding.text
                ),
                None,
            )
            if hit is None:
                errors.append(str(finding))
            else:
                used.add(hit)
    if not explicit:
        for n, (p, snippet, _why) in enumerate(ALLOWED):
            if n not in used and (root / p).exists():
                errors.append(f"{p}: stale ALLOWED entry (matches no invocation): {snippet!r}")
    return errors


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.split("\n\n", 1)[0])
    parser.add_argument("files", nargs="*", help="scan only these files")
    parser.add_argument(
        "--root", type=Path, default=Path(__file__).resolve().parents[1], help="tree to scan"
    )
    args = parser.parse_args(argv)
    errors = check(args.root, args.files)
    for line in errors:
        print(line)
    if errors:
        print(
            f'\n{len(errors)} problem(s). Run bundled tools as `python3 -I -S "$TOOL"` (run.py, '
            "ADR-0013) and give every other local python `-I` (add `-S` when it needs only the "
            "standard library)."
        )
        return 1
    print("check_python_invocations: every local Python invocation is isolated (-I).")
    return 0


if __name__ == "__main__":
    sys.exit(main())
