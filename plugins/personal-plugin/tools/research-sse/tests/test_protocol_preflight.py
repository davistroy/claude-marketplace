"""The research-topic preflight, run from the shipped protocol text against real and forged output.

``references/research-provider-protocols.md`` checks the exit-code contract before it spends a
multi-minute request: it reads ``run.py --exit-codes`` through the isolated launcher and compares
six codes. These tests run that exact shell text, so the gate is proven to pass on the real tool
and to fail on drift, a wrong type, or output that is not the contract.
"""

from __future__ import annotations

import json
import re
import shutil
import subprocess
import sys
from pathlib import Path

import pytest

from research_sse.__main__ import exit_codes

TOOL_DIR = Path(__file__).resolve().parents[1]
PROTOCOLS = TOOL_DIR.parents[1] / "references" / "research-provider-protocols.md"

pytestmark = pytest.mark.skipif(
    sys.platform == "win32" or shutil.which("bash") is None or shutil.which("python3") is None,
    reason="the protocol block is bash that calls python3",
)


def _request_block() -> str:
    text = PROTOCOLS.read_text(encoding="utf-8")
    section = re.search(r"^## Anthropic Claude Protocol\n(.*?)(?=^## )", text, re.S | re.M)
    assert section, "Anthropic section missing"
    blocks = re.findall(r"```bash\n(.*?)\n```", section.group(1), re.S)
    return next(b for b in blocks if "-d '{" in b)


def _preflight() -> tuple[str, str]:
    """(setup lines, preflight lines) of the shipped request block."""
    block = _request_block()
    lines = block.splitlines()
    setup = "\n".join(lines[:3])
    start = next(i for i, ln in enumerate(lines) if ln.startswith("EXIT_CODES=$("))
    ends = [i for i, ln in enumerate(lines) if "preflight failed" in ln]
    assert len(ends) == 2, ends
    return setup, "\n".join(lines[start : ends[1] + 1])


def test_block_finds_the_tool_from_the_plugin_dir_and_never_searches() -> None:
    block = _request_block()
    assert block.splitlines()[0] == 'PLUGIN_DIR="[PLUGIN_DIR]"'
    assert 'TOOL="$PLUGIN_DIR/tools/research-sse/run.py"' in block
    assert "find ~" not in block and "PYTHONPATH=" not in block
    assert '| python3 -I -S "$TOOL" >"$BODY" 2>"$META"' in block
    assert not re.search(r"python3?\s+-(?:m|c)\b", block), "a python call without -I"


def test_preflight_passes_against_the_real_tool(tmp_path: Path) -> None:
    setup, preflight = _preflight()
    script = setup.replace("[PLUGIN_DIR]", str(TOOL_DIR.parents[1])) + "\n" + preflight
    proc = subprocess.run(
        ["bash", "-c", script + "\necho PASSED"], cwd=tmp_path, capture_output=True, text=True
    )
    assert proc.returncode == 0, proc.stdout + proc.stderr
    assert "PASSED" in proc.stdout


@pytest.mark.parametrize(
    "forged",
    [
        {**exit_codes(), "EXIT_REFUSAL": 9},
        {**exit_codes(), "EXIT_OK": "0"},
        {**exit_codes(), "EXIT_OK": 0.0},
        {**exit_codes(), "EXIT_INCOMPLETE": True},
        {k: v for k, v in exit_codes().items() if k != "EXIT_EMPTY_OUTPUT"},
        [0, 4, 5, 6, 7, 8],
        "",
        "not json",
        # Round-1 review: a duplicate key was accepted, the last value winning.
        '{"EXIT_REFUSAL": 9, ' + json.dumps(exit_codes())[1:],
    ],
    ids=["drift", "string", "float", "bool", "missing", "list", "empty", "garbage", "duplicate"],
)
def test_preflight_fails_closed_on_forged_output(tmp_path: Path, forged) -> None:
    _, preflight = _preflight()
    gate = preflight.split("\n", 2)[2]  # drop the two lines that run the tool
    assert gate.startswith("printf '%s' \"$EXIT_CODES\" | python3 -I -S -c ")
    value = forged if isinstance(forged, str) else json.dumps(forged)
    script = f'EXIT_CODES="$1"\n{gate}\necho PASSED'
    proc = subprocess.run(
        ["bash", "-c", script, "gate", value], cwd=tmp_path, capture_output=True, text=True
    )
    assert proc.returncode != 0, (value, proc.stdout)
    assert "PASSED" not in proc.stdout
    assert "preflight failed" in proc.stdout
