"""``scripts/check_python_invocations.py`` must pass the shipped corpus and fail every bad form.

CLAUDE.md: a gate that cannot fail is worse than none, so each forbidden invocation is planted in
a throwaway plugin tree and the script, run as CI runs it, must exit non-zero on it.
"""

from __future__ import annotations

import subprocess
import sys
from pathlib import Path

import pytest

REPO = Path(__file__).resolve().parents[1]
SCRIPT = REPO / "scripts" / "check_python_invocations.py"


def _run(*args: str) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        [sys.executable, "-I", str(SCRIPT), *args], capture_output=True, text=True, cwd=REPO
    )


def _tree(tmp_path: Path, body: str, where: str = "skills/demo/SKILL.md") -> Path:
    path = tmp_path / "plugins" / "demo-plugin" / where
    path.parent.mkdir(parents=True)
    path.write_text(
        "---\nname: demo\ndescription: demo\nallowed-tools: Bash(python3:*)\n---\n\n" + body,
        encoding="utf-8",
    )
    return tmp_path


def test_the_shipped_corpus_passes() -> None:
    proc = _run()
    assert proc.returncode == 0, proc.stdout + proc.stderr
    assert "every local Python invocation is isolated" in proc.stdout


@pytest.mark.parametrize(
    "body",
    [
        "```bash\npython -m json.tool data.json\n```\n",
        "```bash\npython3 -m task_sync status\n```\n",
        "```bash\npython3 -c 'import json'\n```\n",
        '```bash\nPYTHONPATH="$TOOL_SRC" python3 -I -S -m tool\n```\n',
        "Set `PYTHONPATH=src` first.\n",
        "```bash\npython3 - \"$X\" <<'PY'\nprint(1)\nPY\n```\n",
        "```bash\ncat x.json | python3 -c \\\n  'import json'\n```\n",
        '```bash\nOUT=$(echo "$R" | python3 -c "import sys,json")\n```\n',
        '!`python3 -c "import pptx" 2>/dev/null || echo missing`\n',
        "Run it (`python -m http.server 8000`) and open the page.\n",
        "```bash\npython3 -S -c 'import json'\n```\n",
        "```bash\npython3.12 -m venv .venv\n```\n",
        "```bash\n.venv/bin/python -m pytest\n```\n",
        "```bash\npython3 .tmp/build.py\n```\n",
        "```\nexec python3 -m tool\n```\n",
    ],
    ids=[
        "m-module",
        "m-tool",
        "c",
        "pythonpath-prefix",
        "pythonpath-prose",
        "stdin-heredoc",
        "continued-pipe",
        "command-substitution",
        "injection",
        "inline-code",
        "S-without-I",
        "versioned-interpreter",
        "path-interpreter",
        "script-mode",
        "exec-wrapper",
    ],
)
def test_each_bad_form_fails(tmp_path: Path, body: str) -> None:
    root = _tree(tmp_path, body)
    proc = _run("--root", str(root))
    assert proc.returncode == 1, (body, proc.stdout)
    assert "plugins/demo-plugin/skills/demo/SKILL.md:" in proc.stdout


@pytest.mark.parametrize("where", ["agents/a.md", "references/sub/r.md", "commands/c.md"])
def test_agents_references_and_commands_are_scanned(tmp_path: Path, where: str) -> None:
    root = _tree(tmp_path, "```bash\npython3 -c 'print(1)'\n```\n", where=where)
    assert _run("--root", str(root)).returncode == 1


@pytest.mark.parametrize(
    "body",
    [
        '```bash\npython3 -I -S "$TOOL" status\n```\n',
        '```bash\npython -I -c "import lxml" 2>/dev/null || echo missing\n```\n',
        '```bash\necho "$J" | python3 -I -S -c "import json"\n```\n',
        "```bash\npython3 -IS -c 'import json'\n```\n",
        "```bash\npython3 -W ignore -I -m json.tool x\n```\n",
        '!`python3 -I -c "import pptx" 2>/dev/null || echo missing`\n',
        "```bash\npython3 --version\n```\n",
        "```bash\nssh host \"python3 -c 'import vllm'\"\n```\n",
        "    vllm: \"docker exec box python3 -c 'import vllm'\"\n",
        "```python\nimport subprocess\nsubprocess.run(['python3', '-m', 'x'])\n```\n",
        "Requires `python-docx` and Python 3.10+; parse it with python3 where needed.\n",
        "| `python-pptx error` | python-docx missing | install python-docx |\n",
        "Fenced blocks tagged with `python`, `bash`, etc.\n",
        "Replaces the inline `python3` heredoc.\n",
        "`--type python|node|docs`\n",
        "Python's `-m` and `-c` modes put the current directory first.\n",
    ],
    ids=[
        "launcher",
        "dep-check",
        "pipe-isolated",
        "flag-cluster",
        "W-then-I",
        "injection-isolated",
        "version",
        "ssh-remote",
        "docker-remote",
        "python-fence",
        "prose",
        "table-prose",
        "lang-tag",
        "bare-word-in-code",
        "type-option",
        "mode-names",
    ],
)
def test_good_forms_and_prose_pass(tmp_path: Path, body: str) -> None:
    root = _tree(tmp_path, body)
    proc = _run("--root", str(root))
    assert proc.returncode == 0, (body, proc.stdout)


def test_frontmatter_and_archives_are_not_scanned(tmp_path: Path) -> None:
    root = _tree(tmp_path, "Nothing here.\n")
    archived = root / "plugins" / "demo-plugin" / "references" / "archive" / "old.md"
    archived.parent.mkdir(parents=True)
    archived.write_text("```bash\nPYTHONPATH=src python -m tool\n```\n", encoding="utf-8")
    assert _run("--root", str(root)).returncode == 0


def test_explicit_files_are_scanned(tmp_path: Path) -> None:
    root = _tree(tmp_path, "```bash\npython3 -m tool\n```\n")
    bad = root / "plugins" / "demo-plugin" / "skills" / "demo" / "SKILL.md"
    assert _run(str(bad)).returncode == 1


def test_allowed_entries_are_exact_and_go_stale(tmp_path: Path, monkeypatch) -> None:
    """An ALLOWED entry exempts only its exact line, and one that matches nothing fails."""
    sys.path.insert(0, str(SCRIPT.parent))
    try:
        import check_python_invocations as cpi
    finally:
        sys.path.pop(0)
    root = _tree(tmp_path, "```bash\ncurl x | python3 -c 'remote'\npython3 -c 'local'\n```\n")
    rel = "plugins/demo-plugin/skills/demo/SKILL.md"
    monkeypatch.setattr(cpi, "ALLOWED", ((rel, "curl x | python3 -c 'remote'", "remote"),))
    errors = cpi.check(root)
    assert len(errors) == 1 and "'local'" in errors[0]
    monkeypatch.setattr(cpi, "ALLOWED", ((rel, "no such line", "stale"),))
    errors = cpi.check(root)
    assert any("stale ALLOWED entry" in e for e in errors)


#: Round-1 review F5: forms the first version missed. Each must fail.
_MORE_BAD = {
    "heredoc-no-args": "```bash\npython3 <<EOF\nprint(1)\nEOF\n```\n",
    "redirect-no-args": "```bash\npython3 < x.py\n```\n",
    "pipe-no-args": "```bash\necho 'print(1)' | python3\n```\n",
    "free-threaded": "```bash\npython3.13t -c 'print(1)'\n```\n",
    "pypy3": "```bash\npypy3 -m json.tool x\n```\n",
    "py-launcher": "```powershell\npy -3 -m json.tool x\n```\n",
    "env-i": "```bash\nenv -i HOME=/x python3 -c 1\n```\n",
    "env-var": "```bash\nenv FOO=1 python3 -m x\n```\n",
    "sudo-E": "```bash\nsudo -E python3 -m x\n```\n",
    "sudo-u": "```bash\nsudo -u bob python3 -m x\n```\n",
    "xargs": "```bash\nls | xargs -n1 python3 -c 1\n```\n",
    "nice": "```bash\nnice -n 5 python3 -m x\n```\n",
    "timeout": "```bash\ntimeout 30 python3 -m x\n```\n",
    "uv-run": "```bash\nuv run --with rich python -m x\n```\n",
    "exec": "```bash\nexec python3 -m x\n```\n",
    "command": "```bash\ncommand python3 -m x\n```\n",
    "bash-c": '```bash\nbash -c "python3 -m x"\n```\n',
    "sh-c": "```bash\nsh -c 'cd /tmp && python3 -c 1'\n```\n",
    "double-quoted-name": '```bash\n"python3" -m x\n```\n',
    "single-quoted-name": "```bash\n'python3' -m x\n```\n",
    "escaped-name": "```bash\n\\python3 -m x\n```\n",
    "if": "```bash\nif python3 -c 'import x'; then echo ok; fi\n```\n",
    "bang": "```bash\n! python3 -c 'import x'\n```\n",
    "brace": "```bash\n{ python3 -c 1; }\n```\n",
    "then": "```bash\nif true; then python3 -c 1; fi\n```\n",
    "do": "```bash\nfor f in a; do python3 -c 1; done\n```\n",
    "and": "```bash\ntrue && python3 -c 1\n```\n",
    "or": "```bash\nfalse || python3 -c 1\n```\n",
    "semicolon": "```bash\ncd x; python3 -c 1\n```\n",
    "subshell": "```bash\nX=$(python3 -c 1)\n```\n",
    "backtick-sub": "```bash\nX=`python3 -c 1`\n```\n",
    "E-s-P-still-flagged": "```bash\npython3 -E -s -P -c 1\n```\n",
    "pythonpath-in-text-fence": "```text\nPYTHONPATH=src python -m tool\n```\n",
}


@pytest.mark.parametrize("case", sorted(_MORE_BAD))
def test_each_round_2_bad_form_fails(tmp_path: Path, case: str) -> None:
    root = _tree(tmp_path, _MORE_BAD[case])
    proc = _run("--root", str(root))
    assert proc.returncode == 1, (case, proc.stdout)


_MORE_GOOD = {
    "isolated-heredoc": "```bash\npython3 -I -S - <<EOF\nprint(1)\nEOF\n```\n",
    "isolated-pipe": "```bash\necho 1 | python3 -I -S\n```\n",
    "sudo-isolated": "```bash\nsudo -E python3 -I -m x\n```\n",
    "bash-c-isolated": '```bash\nbash -c "python3 -I -m x"\n```\n',
    "py-launcher-isolated": "```powershell\npy -3 -I -m json.tool x\n```\n",
    "string-mention": '```bash\necho "use python3 -m x"\n```\n',
    "ssh-with-separators": '```bash\nssh host "cd x; python3 -m y"\n```\n',
    "transcript-fence": "```\n(d) .gitignore written (python)\n```\n",
    "text-fence-query": '```text\n"python" "[vulnerability-type]" exploit\n```\n',
    "mention-in-span": "Use a system `python3` outside the repo.\n",
    "pythonic-word": "Requires `python-docx`; see `pythonw`.\n",
}


@pytest.mark.parametrize("case", sorted(_MORE_GOOD))
def test_each_round_2_good_form_passes(tmp_path: Path, case: str) -> None:
    root = _tree(tmp_path, _MORE_GOOD[case])
    proc = _run("--root", str(root))
    assert proc.returncode == 0, (case, proc.stdout)


def test_an_allowed_line_with_anything_appended_fails(tmp_path: Path, monkeypatch) -> None:
    """Round-1 review F5(a): the allowlist matched by substring, so an appended command passed."""
    sys.path.insert(0, str(SCRIPT.parent))
    try:
        import check_python_invocations as cpi
    finally:
        sys.path.pop(0)
    rel = "plugins/demo-plugin/skills/demo/SKILL.md"
    allowed = "curl x | python3 -c 'remote'"
    monkeypatch.setattr(cpi, "ALLOWED", ((rel, allowed, "remote"),))
    assert cpi.check(_tree(tmp_path / "a", f"```bash\n  {allowed}  \n```\n")) == []
    errors = cpi.check(_tree(tmp_path / "b", f"```bash\n{allowed}; python3 -m evil_local\n```\n"))
    assert errors and "stale ALLOWED entry" in errors[-1]
    errors = cpi.check(_tree(tmp_path / "c", f"```bash\n{allowed} \\\n  ; python3 -m evil\n```\n"))
    assert any("without -I" in e for e in errors)


def test_the_pre_a30_corpus_still_fails() -> None:
    """The plugin tree before A30 (ee21362) must still produce findings."""
    import tarfile
    import tempfile

    archive = subprocess.run(
        ["git", "archive", "ee21362", "plugins"], cwd=REPO, capture_output=True, check=False
    )
    if archive.returncode != 0:
        pytest.skip("history not available (shallow clone)")
    with tempfile.TemporaryDirectory() as tmp:
        import io

        with tarfile.open(fileobj=io.BytesIO(archive.stdout)) as tar:
            try:
                tar.extractall(tmp, filter="data")
            except TypeError:  # pragma: no cover - Python without extraction filters
                tar.extractall(tmp)  # noqa: S202 - our own git history
        proc = _run("--root", tmp)
    assert proc.returncode == 1
    assert proc.stdout.count("without -I") + proc.stdout.count("PYTHONPATH=") >= 60


#: Second adversarial review F5: forms the round-2 parser still missed. Each must fail.
_ROUND_4_BAD = {
    "m-cluster-with-I": "```bash\npython3 -mIPython\n```\n",
    "c-cluster-with-I": "```bash\npython3 -cI 'print(1)'\n```\n",
    "env-by-path": "```bash\n/usr/bin/env python3 -c 1\n```\n",
    "leading-redirect": "```bash\n2>/dev/null python3 -c 1\n```\n",
    "split-redirect": "```bash\n2> /dev/null python3 -c 1\n```\n",
    "escaped-quote": "```bash\necho don\\'t; python3 -c 1\n```\n",
    "text-fence": "```text\npython3 -m json.tool x\n```\n",
    "text-fence-prompt": "```text\n$ python3 -c 1\n```\n",
    "console-prompt": "```console\n$ python3 -m x\n```\n",
    "shell-session": "```shell-session\n> python3 -m x\n```\n",
    "bash-session": "```bash-session\n$ python3 -m x\n```\n",
    "markdown-fence": "```markdown\nRun `python3 -m x` now\n```\n",
    "time-p": "```bash\ntime -p python3 -m x\n```\n",
    "exec-a": "```bash\nexec -a name python3 -m x\n```\n",
    "command-p": "```bash\ncommand -p python3 -m x\n```\n",
    "stdbuf": "```bash\nstdbuf -oL python3 -m x\n```\n",
    "caffeinate": "```bash\ncaffeinate -i python3 -m x\n```\n",
    "arch": "```bash\narch -arch x86_64 python3 -m x\n```\n",
    "pyenv-exec": "```bash\npyenv exec python3 -m x\n```\n",
    "conda-run": "```bash\nconda run -n env python -m x\n```\n",
    "uvx": "```bash\nuvx --from x python -m y\n```\n",
}


@pytest.mark.parametrize("case", sorted(_ROUND_4_BAD))
def test_each_round_4_bad_form_fails(tmp_path: Path, case: str) -> None:
    root = _tree(tmp_path, _ROUND_4_BAD[case])
    proc = _run("--root", str(root))
    assert proc.returncode == 1, (case, proc.stdout)


_ROUND_4_GOOD = {
    "I-then-m": "```bash\npython3 -Im json.tool x\n```\n",
    "W-arg-then-I": "```bash\npython3 -W ignore -I -c 1\n```\n",
    "attached-W-then-I": "```bash\npython3 -Wignore -I -c 1\n```\n",
    "env-by-path-isolated": "```bash\n/usr/bin/env python3 -I -c 1\n```\n",
    "redirect-isolated": "```bash\n2>/dev/null python3 -I -S -c 1\n```\n",
    "text-fence-isolated": "```text\n$ python3 -I -S -c 1\n```\n",
    "text-fence-output": "```text\nUsing python 3.12 from pyenv\n```\n",
}


@pytest.mark.parametrize("case", sorted(_ROUND_4_GOOD))
def test_each_round_4_good_form_passes(tmp_path: Path, case: str) -> None:
    root = _tree(tmp_path, _ROUND_4_GOOD[case])
    proc = _run("--root", str(root))
    assert proc.returncode == 0, (case, proc.stdout)


def test_an_allowed_line_must_occur_once(tmp_path: Path, monkeypatch) -> None:
    """Second review F6: the allowlist matches text, so a copy of the line elsewhere passed."""
    sys.path.insert(0, str(SCRIPT.parent))
    try:
        import check_python_invocations as cpi
    finally:
        sys.path.pop(0)
    rel = "plugins/demo-plugin/skills/demo/SKILL.md"
    allowed = "curl x | python3 -c 'remote'"
    monkeypatch.setattr(cpi, "ALLOWED", ((rel, allowed, "remote"),))
    body = f"```bash\n{allowed}\n```\n\nLater:\n\n```bash\n{allowed}\n```\n"
    errors = cpi.check(_tree(tmp_path, body))
    assert any("occurs 2 times" in e for e in errors), errors
