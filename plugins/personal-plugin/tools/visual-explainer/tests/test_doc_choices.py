"""The docs must offer only values the CLI accepts.

The allowed values come from ``create_parser()``, never from a copy, so the
test cannot drift into agreeing with a wrong doc. E092 found the skill and
README offering ``--resolution low|medium`` while argparse accepts only
``standard|high``.
"""

from __future__ import annotations

import re
from pathlib import Path

import pytest

from visual_explainer.cli import create_parser

TOOL_DIR = Path(__file__).resolve().parent.parent
DOCS = [
    TOOL_DIR / "README.md",
    TOOL_DIR.parent.parent / "skills" / "visual-explainer" / "SKILL.md",
]
CHOICE_FLAGS = ["--resolution", "--aspect-ratio"]


def _choices(flag: str) -> set[str]:
    for action in create_parser()._actions:
        if flag in action.option_strings:
            assert action.choices, f"{flag} has no choices"
            return {str(c) for c in action.choices}
    raise AssertionError(f"{flag} is not a CLI option")


def _documented_values(text: str, flag: str) -> list[tuple[int, str]]:
    """Every value the doc offers for ``flag``: table rows and inline uses."""
    found: list[tuple[int, str]] = []
    inline = re.compile(re.escape(flag) + r'[ =]"?([A-Za-z0-9:]+)')
    for lineno, line in enumerate(text.splitlines(), 1):
        cells = [c.strip() for c in line.strip().strip("|").split("|")]
        if line.lstrip().startswith("|") and cells and cells[0] == f"`{flag}`":
            # | `--flag` | default | options | description |
            found.append((lineno, cells[1].strip("`")))
            found += [(lineno, v.strip().strip("`")) for v in cells[2].split(",")]
            continue
        found += [(lineno, m.group(1)) for m in inline.finditer(line)]
    return found


@pytest.mark.parametrize("doc", DOCS, ids=lambda p: p.name)
@pytest.mark.parametrize("flag", CHOICE_FLAGS)
def test_documented_values_are_accepted(doc: Path, flag: str) -> None:
    if not doc.exists():
        pytest.skip(f"{doc} not present in this checkout")
    allowed = _choices(flag)
    found = _documented_values(doc.read_text(encoding="utf-8"), flag)
    bad = [(n, v) for n, v in found if v not in allowed]
    assert not bad, f"{doc.name} offers {flag} values the CLI rejects {sorted(allowed)}: {bad}"


def test_extractor_catches_bad_values() -> None:
    """Negative test: the extractor must see both a bad table row and a bad inline use."""
    text = (
        "| `--resolution` | high | low, medium, high | Image quality |\n"
        "Use `--resolution medium` for speed.\n"
        '--aspect-ratio "21:9"\n'
    )
    res = {v for _, v in _documented_values(text, "--resolution")}
    assert {"low", "medium"} <= res - _choices("--resolution")
    ar = {v for _, v in _documented_values(text, "--aspect-ratio")}
    assert "21:9" in ar - _choices("--aspect-ratio")
