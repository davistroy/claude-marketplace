#!/usr/bin/env python3
r"""Fail the build when plugin text runs Python in a way the current directory can hijack.

ADR-0013 / LAB_NOTEBOOK E074-E076 (A30). ``python -m x``, ``python -c ...``, ``python - <<EOF``,
``echo ... | python`` and ``python script.py`` put a directory the skill does not own on
``sys.path``, ahead of the standard library: for ``-m``, ``-c`` and stdin it is the current
directory, which is usually the user's or a target repository. A ``json.py`` or a package of the
tool's name there runs in place of the real code. ``-I`` (isolated mode) keeps the current
directory, the script's directory, ``PYTHONPATH`` and the user site off the path. So every Python
a skill, agent, reference or command runs on this machine must carry ``-I`` among its leading
flags, and bundled tools start through ``python3 -I -S <tool>/run.py``. ``PYTHONPATH=`` is
forbidden outright: under ``-I`` it does nothing, so a line that sets it relies on the old form.

What is scanned: ``plugins/*/skills/**/*.md``, ``plugins/*/agents/*.md``,
``plugins/*/references/**/*.md`` and ``plugins/*/commands/*.md``, minus ``archive/``
directories (history, not instructions). Frontmatter is skipped. Shell text is every line of a
shell fence (``bash sh shell zsh console powershell ps1 pwsh``), of an untagged fence, and of a
``yaml``, ``text``, ``txt``, ``plaintext``, ``markdown``, ``md``, ``shell-session`` or
``bash-session`` fence (subagent prompts carry live commands in ``text`` fences), with a leading
``$ `` or ``> `` prompt removed and lines ending in ``\`` joined; plus every inline code span and
every ``!`` injection. Fences in other languages (``python``, ``json``, ``javascript``, ...) are
source, not shell, and are skipped; prose outside code is not shell.

How an invocation is found: the shell text is cut into simple commands at ``|``, ``||``, ``&&``,
``;``, ``&``, ``(``, ``$(``, a backtick and a newline, outside quotes (a backslash escapes the
next character, so ``don\'t`` opens no quote). Each command's leading ``VAR=value``
assignments, redirections (``2>/dev/null``), shell keywords (``if then do else elif while until
! { }``) and wrappers with their options are skipped: ``env``, ``sudo``, ``xargs``, ``nice``,
``timeout N``, ``time``, ``nohup``, ``exec [-a X]``, ``command``, ``builtin``, ``stdbuf``,
``caffeinate``, ``arch -arch X``, ``uvx``, ``uv run``, ``poetry run``, ``pyenv exec`` and ``conda
run``, matched by base name (``/usr/bin/env`` is ``env``). The word left is the command. Its
quotes, a leading ``\`` and any directory are removed, and it is an invocation when what is
left is ``python``, ``python3``, ``python3.N``, ``python3.Nt``, ``pypy``, ``pypy3`` or ``py``
followed by a ``-3``-style version flag. The text after ``bash -c`` / ``sh -c`` / ``zsh -c`` /
``dash -c`` is scanned the same way. Every invocation must carry ``-I`` among its leading flags
(``-IS`` style clusters count; a cluster is read letter by letter and ``m``/``c``/``W``/``X``
take an argument, so ``-mIPython`` is not ``-I``), whatever follows: a script, ``-m``, ``-c``, a
heredoc, a redirect, a pipe, or nothing. ``--version`` and ``--help`` alone run no code and
pass. A bare name alone in an inline code span or a non-shell fence (``python3``, ``(python)``)
is a mention, and a quoted name in a ``text``/``markdown`` fence is a search term. Known false
positive, kept on purpose: ``-E -s -P`` also keeps the current directory off the path but is
flagged; write ``-I``.

Out of scope (not detected): indirection such as ``$PY -c``, ``"$(command -v python3)"``,
``eval``, ``find -exec python3``, ``parallel``, aliases and functions; indented (non-fenced)
code blocks; Python started from inside Python (``subprocess.run(["python3", ...])``).

Commands whose first word is ``ssh``, ``docker``, ``kubectl`` or ``podman`` run remotely and are
out of scope: their current directory is not the user's, and ``-I`` would hide the remote
user-site packages they rely on. Commands that run remotely without saying so (a list headed "SSH
commands"), or that must run a repository's own script, are listed in ``ALLOWED`` with the whole
line, compared after stripping surrounding whitespace only, and a reason. Each such line must
occur exactly once in its file (the allowlist matches text, not position, so a copy would ride
along); any edit to it makes it fail again until it is reviewed, and an ``ALLOWED`` entry that
matches nothing is itself an error.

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

#: (path relative to the root, the whole line, why it may stay as it is).
ALLOWED: tuple[tuple[str, str, str], ...] = (
    (
        "plugins/personal-plugin/skills/jetson-recon/SKILL.md",
        "10. Slots: `curl -s http://localhost:8080/slots | python3 -c 'import sys,json; s=json.load(sys.stdin); print(\"Slots:\", len(s))'`",  # noqa: E501
        "Check 5 'SSH commands': runs on the Jetson over ssh, in the remote home directory",
    ),
    (
        "plugins/personal-plugin/skills/jetson-audit/SKILL.md",
        'python3 -c \'import sys,json; r=json.load(sys.stdin); u=r.get("usage",{}); print(f"Tokens: {u.get(\\"completion_tokens\\",\\"?\\")}, Gen speed: check /slots endpoint")\'',  # noqa: E501
        "Check 4 block runs on the Jetson over ssh (allowed-tools grants only ssh and curl)",
    ),
    (
        "plugins/personal-plugin/skills/jetson-audit/SKILL.md",
        'curl -s http://localhost:8080/slots 2>/dev/null | python3 -c \'import sys,json; s=json.load(sys.stdin); print(f"Slots: {len(s)}, Busy: {sum(1 for x in s if x.get(\\"is_processing\\",False))}")\' 2>/dev/null',  # noqa: E501
        "Check 4 block runs on the Jetson over ssh (allowed-tools grants only ssh and curl)",
    ),
    (
        "plugins/personal-plugin/skills/wiki/SKILL.md",
        "| Skill-native lint checks | **Delegate:** if `tools/lint.py` exists, run `python3 tools/lint.py` (and its documented flags) instead of reimplementing checks; report its output verbatim |",  # noqa: E501
        "runs the wiki repository's own lint tool by design; -I would drop the script's directory from sys.path and break its sibling imports, and repository code runs either way",  # noqa: E501
    ),
)

_FENCE = re.compile(r"^\s*(`{3,}|~{3,})\s*([\w+-]*)")
_PYTHON_FENCES = {"python", "py", "python3", "pycon"}
#: Fences whose every line is shell: a bare interpreter with no arguments is stdin mode there.
_SHELL_FENCES = {"bash", "sh", "shell", "zsh", "console", "powershell", "ps1", "pwsh"}
#: Fences that may hold commands but also prose or transcripts: scanned, but a bare name with no
#: arguments (``(python)``) is read as a mention.
_MIXED_FENCES = {
    "",
    "markdown",
    "md",
    "yaml",
    "yml",
    "text",
    "txt",
    "plaintext",
    "shell-session",
    "bash-session",
}
#: Prose-heavy fences (search queries, output samples): a quoted name there (``"python"``) is a
#: search term, not a command.
_TEXT_FENCES = {"text", "txt", "plaintext", "markdown", "md"}
#: A leading shell prompt in a transcript-style fence line.
_PROMPT = re.compile(r"^(\s*)(?:\$|>)\s+")
#: A leading redirection word (``2>/dev/null``, ``>out``, ``<in``); a bare operator takes the
#: next word as its target.
_REDIRECT = re.compile(r"\d*(?:[<>]{1,2}|&>{1,2})(&?\d+|-)?(\S*)")
_INLINE = re.compile(r"`([^`\n]+)`")
_INTERPRETER = re.compile(r"(?:python(?:3(?:\.\d+t?)?)?|pypy3?(?:\.\d+)?)")
_PY_LAUNCHER_VERSION = re.compile(r"-\d+(?:\.\d+)?(?:-(?:32|64))?")
_ASSIGNMENT = re.compile(r"[A-Za-z_][A-Za-z0-9_]*=")
_KEYWORDS = {"if", "then", "do", "else", "elif", "while", "until", "!", "{", "}"}
_PLAIN_WRAPPERS = {"nohup", "builtin"}
#: wrapper -> options that take a separate argument
_OPTION_WRAPPERS = {
    "env": {"-u", "--unset", "-C", "--chdir", "-S", "--split-string"},
    "sudo": {"-u", "-g", "-C", "-D", "-h", "-p", "-r", "-t", "-U", "-T", "-R"},
    "xargs": {"-n", "-L", "-P", "-I", "-d", "-E", "-s", "-a", "-l", "-i"},
    "nice": {"-n"},
    "timeout": {"-s", "--signal", "-k", "--kill-after"},
    "time": set(),
    "exec": {"-a"},
    "command": set(),
    "stdbuf": {"-i", "-o", "-e"},
    "caffeinate": {"-t", "-w"},
    "arch": {"-arch"},
    "uvx": {"--with", "--from", "--python", "-p"},
}
#: (runner, subcommand) -> options that take a separate argument
_RUNNERS = {
    ("uv", "run"): {"--with", "--python", "-p", "--project", "--directory", "--from"},
    ("poetry", "run"): set(),
    ("pyenv", "exec"): set(),
    ("conda", "run"): {"-n", "--name", "-p", "--prefix", "--cwd"},
}
_NAMES = re.compile(r"(?<![\w-])(?:python[\d.t]*|pypy[\d.]*|py)(?![\w-])|PYTHONPATH=")
_REMOTE = {"ssh", "docker", "kubectl", "podman"}
_SHELLS = {"bash", "sh", "zsh", "dash"}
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
    """True when ``-I`` is among the leading flags, None when the call runs no code.

    Each short-option cluster is read letter by letter: ``m`` and ``c`` end the options (their
    argument follows), ``W`` and ``X`` take an argument (the rest of the cluster or the next word),
    so ``-mIPython`` is ``-m IPython``, not ``-I``.
    """
    if args and args[0] in _NO_CODE:
        return None
    i = 0
    while i < len(args):
        tok = args[i]
        if not tok.startswith("-") or tok in ("-", "--"):
            return False
        if tok.startswith("--"):
            i += 1
            continue
        letters = tok[1:]
        for n, ch in enumerate(letters):
            if ch == "I":
                return True
            if ch in "mc":
                return False
            if ch in "WX":
                if n + 1 == len(letters):
                    i += 1  # the argument is the next word
                break
        i += 1
    return False


def _split_commands(text: str) -> list[str]:
    """Cut shell text into simple commands at separators that are outside quotes."""
    out, cur, quote, i = [], [], "", 0
    while i < len(text):
        ch = text[i]
        if quote:
            cur.append(ch)
            if ch == "\\" and quote == '"' and i + 1 < len(text):
                cur.append(text[i + 1])
                i += 2
                continue
            if ch == quote:
                quote = ""
            i += 1
            continue
        if ch == "\\" and i + 1 < len(text):  # an escaped character opens nothing
            cur.append(text[i : i + 2])
            i += 2
            continue
        if ch in "'\"":
            quote = ch
            cur.append(ch)
        elif text.startswith("$(", i):
            out.append("".join(cur))
            cur = []
            i += 2
            continue
        elif ch in "|;&()`\n":
            out.append("".join(cur))
            cur = []
        else:
            cur.append(ch)
        i += 1
    out.append("".join(cur))
    return out


def _words(command: str) -> list[str]:
    """Whitespace-separated words, keeping quoted runs together (quotes left in place)."""
    words, cur, quote, escaped = [], [], "", False
    for ch in command:
        if escaped:
            cur.append(ch)
            escaped = False
        elif quote:
            cur.append(ch)
            if ch == quote:
                quote = ""
        elif ch == "\\":
            cur.append(ch)
            escaped = True
        elif ch in "'\"":
            quote = ch
            cur.append(ch)
        elif ch.isspace():
            if cur:
                words.append("".join(cur))
                cur = []
        else:
            cur.append(ch)
    if cur:
        words.append("".join(cur))
    return words


def _unquote(word: str) -> str:
    word = word.lstrip("\\")
    if len(word) >= 2 and word[0] == word[-1] and word[0] in "'\"":
        word = word[1:-1]
    return word


def _skip_options(words: list[str], i: int, with_arg: set[str]) -> int:
    while i < len(words) and words[i].startswith("-"):
        i += 2 if words[i] in with_arg else 1
    return i


def _base(word: str) -> str:
    return re.split(r"[/\\]", _unquote(word))[-1]


def _command_start(words: list[str]) -> int:
    """Index of the command word after assignments, redirections, keywords and wrappers."""
    i = 0
    while i < len(words):
        word = _unquote(words[i])
        name = _base(words[i])
        redirect = _REDIRECT.fullmatch(word)
        if redirect:
            i += 1 if redirect.group(2) or redirect.group(1) else 2
        elif _ASSIGNMENT.match(word) or word in _KEYWORDS or name in _PLAIN_WRAPPERS:
            i += 1
        elif name in _OPTION_WRAPPERS:
            i = _skip_options(words, i + 1, _OPTION_WRAPPERS[name])
            if name == "timeout" and i < len(words):
                i += 1  # the duration
        elif i + 1 < len(words) and (name, _unquote(words[i + 1])) in _RUNNERS:
            i = _skip_options(words, i + 2, _RUNNERS[(name, _unquote(words[i + 1]))])
        else:
            return i
    return i


def _interpreter_args(words: list[str], start: int) -> list[str] | None:
    """The arguments after an interpreter word at ``start``, or None when it is not one."""
    if start >= len(words):
        return None
    word = _unquote(words[start])
    if "/" in word or "\\" in word:  # a path to an interpreter: judge its file name
        word = re.split(r"[/\\]", word)[-1]
    args = [_unquote(w) for w in words[start + 1 :]]
    if word == "py" and args and _PY_LAUNCHER_VERSION.fullmatch(args[0]):
        return args[1:]
    if _INTERPRETER.fullmatch(word):
        return args
    return None


def _scan_shell(text: str, mention_ok: bool, quoted_ok: bool = False) -> list[str]:
    """Return a message per unisolated invocation in shell ``text``."""
    problems = []
    for command in _split_commands(text):
        words = _words(command)
        start = _command_start(words)
        if start >= len(words):
            continue
        head = _base(words[start])
        if head in _REMOTE:
            continue
        if head in _SHELLS:
            for n in range(start + 1, len(words) - 1):
                if re.fullmatch(r"-[a-z]*c", words[n]):
                    problems += _scan_shell(_unquote(words[n + 1]), mention_ok=False)
                    break
            continue
        args = _interpreter_args(words, start)
        if args is None or quoted_ok and words[start][:1] in "'\"":
            continue
        if not args and mention_ok and len(words) == 1:
            continue  # `python3` alone in an inline span or a mixed fence names the interpreter
        if _isolated(args) is False:
            problems.append(f"{head} without -I among its leading flags")
    return problems


def _logical_lines(lines: list[str]) -> list[tuple[int, str, str | None, list[str]]]:
    """(first line number, text with continuations joined, fence language or None outside a
    fence, physical lines), skipping frontmatter and fences that are not shell."""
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
        physical = [line]
        joined = line
        while fence is not None and joined.rstrip().endswith("\\") and i + 1 < len(lines):
            i += 1
            physical.append(lines[i])
            joined = joined.rstrip()[:-1] + " " + lines[i]
        if fence is None or lang in _SHELL_FENCES or lang in _MIXED_FENCES:
            out.append((number, joined, None if fence is None else lang, physical))
        i += 1
    return out


def scan_text(rel: str, text: str) -> list[tuple[Finding, list[str]]]:
    """Findings, each with the physical lines it came from (for the exact-line allowlist)."""
    findings = []
    lines = text.splitlines()
    for number, line in enumerate(lines, 1):
        if "PYTHONPATH=" in line:  # anywhere, any fence: there is no good use of it left
            finding = Finding(rel, number, "PYTHONPATH= (start the tool via run.py)", line)
            findings.append((finding, [line]))
    for number, line, lang, physical in _logical_lines(lines):
        if "PYTHONPATH=" in line:
            continue
        if lang is not None:
            line = _PROMPT.sub(r"\1", line, count=1)
            problems = _scan_shell(
                line, mention_ok=lang in _MIXED_FENCES, quoted_ok=lang in _TEXT_FENCES
            )
        else:
            problems = []
            for m in _INLINE.finditer(line):
                problems += _scan_shell(m.group(1), mention_ok=True)
        for message in problems:
            findings.append((Finding(rel, number, message, line), physical))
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
        allowed = {a[1].strip(): n for n, a in enumerate(ALLOWED) if a[0] == rel}
        text = path.read_text(encoding="utf-8")
        stripped = [line.strip() for line in text.splitlines()]
        for whole_line in allowed:
            count = stripped.count(whole_line)
            if count > 1:
                # Text, not position, is allowed: a copy elsewhere in the file would ride along.
                errors.append(
                    f"{rel}: ALLOWED line occurs {count} times, must be once: {whole_line!r}"
                )
        for finding, physical in scan_text(rel, text):
            # Exempt only when every physical line of the finding that names an interpreter is
            # an ALLOWED line, compared whole after stripping surrounding whitespace.
            named = [p.strip() for p in physical if _NAMES.search(p)]
            if named and all(p in allowed for p in named):
                used.update(allowed[p] for p in named)
            else:
                errors.append(str(finding))
    if not explicit:
        for n, (p, whole_line, _why) in enumerate(ALLOWED):
            if n not in used and (root / p).exists():
                errors.append(f"{p}: stale ALLOWED entry (matches no line): {whole_line!r}")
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
