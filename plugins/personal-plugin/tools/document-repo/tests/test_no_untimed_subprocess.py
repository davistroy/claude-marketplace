"""Every subprocess call in `src/` must carry a `timeout=` keyword.

A call without one can hang a run on a stalled git hook, pinentry or filter.
All git goes through `gitrun.py`, which sets the timeout itself and is the one
module exempt. The check walks the AST of every module under `src/`,
so it sees calls that tests never reach. It resolves `import subprocess`,
`import subprocess as sp` and `from subprocess import run [as r]`, so an
alias cannot slip a call past it.
"""

from __future__ import annotations

import ast
from pathlib import Path

import pytest

SRC = Path(__file__).resolve().parent.parent / "src"

# Everything in `subprocess` that starts a child and can block on it.
_BLOCKING = frozenset({"run", "Popen", "check_output", "check_call", "call"})

# The runner owns the timeout: it enforces one with a process-tree kill, not a `timeout=` keyword.
_EXEMPT = frozenset({"gitrun.py"})


def find_untimed_calls(source: str, filename: str = "<src>") -> list[str]:
    """Return one `file:line: name` entry per untimed blocking subprocess call."""
    tree = ast.parse(source, filename=filename)
    module_aliases: set[str] = set()
    func_aliases: dict[str, str] = {}
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            for alias in node.names:
                if alias.name == "subprocess":
                    module_aliases.add(alias.asname or "subprocess")
        elif isinstance(node, ast.ImportFrom) and node.module == "subprocess":
            for alias in node.names:
                if alias.name in _BLOCKING:
                    func_aliases[alias.asname or alias.name] = alias.name

    findings: list[str] = []
    for node in ast.walk(tree):
        if not isinstance(node, ast.Call):
            continue
        func = node.func
        name: str | None = None
        if (
            isinstance(func, ast.Attribute)
            and isinstance(func.value, ast.Name)
            and func.value.id in module_aliases
            and func.attr in _BLOCKING
        ):
            name = func.attr
        elif isinstance(func, ast.Name) and func.id in func_aliases:
            name = func_aliases[func.id]
        if name is None:
            continue
        # `timeout=None` is "wait forever", so it is not a bound.
        timeout = next((kw for kw in node.keywords if kw.arg == "timeout"), None)
        unbounded = timeout is None or (
            isinstance(timeout.value, ast.Constant) and timeout.value.value is None
        )
        if unbounded:
            findings.append(f"{filename}:{node.lineno}: subprocess.{name}")
    return findings


def test_src_has_python_files_to_check() -> None:
    # Guards against the walk silently matching nothing (a path typo would
    # make the real test vacuously green).
    assert len(list(SRC.rglob("*.py"))) > 5


def test_every_src_subprocess_call_has_a_timeout() -> None:
    findings: list[str] = []
    for path in sorted(SRC.rglob("*.py")):
        if path.name in _EXEMPT:
            continue
        findings += find_untimed_calls(path.read_text(encoding="utf-8"), str(path.relative_to(SRC)))
    assert findings == [], "subprocess call without timeout=: " + "; ".join(findings)


@pytest.mark.parametrize("name", sorted(_BLOCKING))
def test_detector_flags_each_blocking_call(name: str) -> None:
    assert find_untimed_calls(f"import subprocess\nsubprocess.{name}(['x'])\n")
    assert not find_untimed_calls(f"import subprocess\nsubprocess.{name}(['x'], timeout=5)\n")


@pytest.mark.parametrize("name", sorted(_BLOCKING))
def test_detector_flags_from_import_and_aliases(name: str) -> None:
    assert find_untimed_calls(f"from subprocess import {name}\n{name}(['x'])\n")
    assert find_untimed_calls(f"from subprocess import {name} as go\ngo(['x'])\n")
    assert find_untimed_calls(f"import subprocess as sp\nsp.{name}(['x'])\n")
    assert not find_untimed_calls(f"from subprocess import {name} as go\ngo(['x'], timeout=1)\n")


def test_detector_rejects_explicit_none_timeout() -> None:
    assert find_untimed_calls("import subprocess\nsubprocess.run(['x'], timeout=None)\n")


def test_detector_ignores_unrelated_calls() -> None:
    assert not find_untimed_calls("import os\nos.run()\nrun(['x'])\n")
    assert not find_untimed_calls("import subprocess\nsubprocess.DEVNULL\n")


def test_exempt_module_exists() -> None:
    # A rename of gitrun.py must not leave a dead exemption behind.
    assert {p.name for p in SRC.rglob("*.py")} >= _EXEMPT
