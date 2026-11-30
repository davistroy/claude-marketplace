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
