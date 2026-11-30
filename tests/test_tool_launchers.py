"""Every bundled tool's ``run.py`` is one launcher text, differing only in its constants block.

ADR-0013: each tool starts through ``python3 -I -S <tool>/run.py``. The copies must stay
byte-identical outside the marked per-tool constants block, or a fix to one (such as the venv
check added in A30) silently misses the others. The constants are checked against the tool
itself: ``PACKAGE`` is the one package under ``src/``; ``NEEDS_SITE`` is true exactly when the
tool's ``pyproject.toml`` declares runtime dependencies; ``REQUIRES`` names one importable module
per runtime dependency (non-empty exactly when ``NEEDS_SITE``) and ``OPTIONAL`` one per package
of the optional-dependency extras. Each tool's own ``tests/test_launcher.py`` proves in that
tool's CI job that every ``REQUIRES`` name really imports (``run.py --check-deps``).
"""

from __future__ import annotations

import ast
import re
from pathlib import Path

import pytest

tomllib = pytest.importorskip("tomllib")

REPO = Path(__file__).resolve().parents[1]
CANONICAL = REPO / "plugins" / "personal-plugin" / "tools" / "document-repo" / "run.py"
BLOCK = re.compile(
    r"^# ---- per-tool constants: the only lines that differ between copies \(ADR-0013\) ----\n"
    r'PACKAGE = "(?P<package>[a-z_][a-z0-9_]*)"\n'
    r"NEEDS_SITE = (?P<needs_site>True|False)\n"
    r"REQUIRES = (?P<requires>\([^\n]*\))\n"
    r"OPTIONAL = (?P<optional>\([^\n]*\))\n"
    r"# ---- end per-tool constants ----\n",
    re.M,
)


def _tool_dirs() -> list[Path]:
    return sorted(p.parent for p in REPO.glob("plugins/*/tools/*/pyproject.toml"))


def _parse(path: Path) -> tuple[str, str, bool]:
    normalized, package, needs_site, _, _ = _parse_all(path)
    return normalized, package, needs_site


def _parse_all(path: Path) -> tuple[str, str, bool, tuple, tuple]:
    text = path.read_text(encoding="utf-8")
    blocks = list(BLOCK.finditer(text))
    assert len(blocks) == 1, f"{path}: expected exactly one constants block, found {len(blocks)}"
    m = blocks[0]
    normalized = text[: m.start()] + "<CONSTANTS>\n" + text[m.end() :]
    requires, optional = ast.literal_eval(m["requires"]), ast.literal_eval(m["optional"])
    for names in (requires, optional):
        assert isinstance(names, tuple) and all(isinstance(n, str) for n in names), names
    return normalized, m["package"], m["needs_site"] == "True", requires, optional


def test_every_tool_has_a_launcher() -> None:
    tools = _tool_dirs()
    # Six tools today; a new one must ship its launcher copy too.
    assert len(tools) >= 6, tools
    missing = [str(t.relative_to(REPO)) for t in tools if not (t / "run.py").is_file()]
    assert not missing, missing


@pytest.mark.parametrize("tool", _tool_dirs(), ids=lambda p: p.name)
def test_launcher_copy_equals_the_canonical_text(tool: Path) -> None:
    canonical, _, _ = _parse(CANONICAL)
    copy, _, _ = _parse(tool / "run.py")
    assert copy == canonical, (
        f"{tool.relative_to(REPO)}/run.py differs from {CANONICAL.relative_to(REPO)} outside the "
        "per-tool constants block; copy the canonical launcher and change only the constants"
    )


@pytest.mark.parametrize("tool", _tool_dirs(), ids=lambda p: p.name)
def test_launcher_constants_match_the_tool(tool: Path) -> None:
    _, package, needs_site = _parse(tool / "run.py")
    packages = sorted(
        p.name
        for p in (tool / "src").iterdir()
        if p.is_dir() and (p / "__init__.py").is_file() and (p / "__main__.py").is_file()
    )
    assert packages == [package], (tool, packages, package)
    project = tomllib.loads((tool / "pyproject.toml").read_text(encoding="utf-8"))["project"]
    deps = project.get("dependencies", [])
    assert needs_site is bool(deps), (
        f"{tool.name}: NEEDS_SITE={needs_site} but pyproject dependencies are {deps!r}; "
        "a stdlib-only tool must not load site-packages, and a tool with dependencies needs them"
    )


@pytest.mark.parametrize(
    "mutation",
    [
        lambda t: t.replace("sys.exit(2)", "sys.exit(3)", 1),
        lambda t: t.replace("OPTIONAL = ()\n# ----", "OPTIONAL = ()\nX = 1\n# ----"),
        lambda t: t.replace("# ---- end per-tool constants ----", "# end", 1),
    ],
    ids=["body-change", "extra-constant", "broken-marker"],
)
def test_the_equality_check_can_fail(tmp_path: Path, mutation) -> None:
    """Negative test: a changed body, an extra constant or a broken marker is caught."""
    bad = tmp_path / "run.py"
    bad.write_text(mutation(CANONICAL.read_text(encoding="utf-8")), encoding="utf-8")
    canonical, _, _ = _parse(CANONICAL)
    with pytest.raises(AssertionError):
        copy, _, _ = _parse(bad)
        assert copy == canonical


@pytest.mark.parametrize("tool", _tool_dirs(), ids=lambda p: p.name)
def test_dependency_modules_match_the_pyproject(tool: Path) -> None:
    _, _, needs_site, requires, optional = _parse_all(tool / "run.py")
    project = tomllib.loads((tool / "pyproject.toml").read_text(encoding="utf-8"))["project"]
    deps = project.get("dependencies", [])
    assert bool(requires) is needs_site, (tool.name, requires)
    assert len(requires) == len(deps), (tool.name, requires, deps)
    assert len(set(requires)) == len(requires) and not set(requires) & set(optional)
    extras = {
        re.split(r"[<>=!~;\[ ]", dep, maxsplit=1)[0].lower()
        for name, group in project.get("optional-dependencies", {}).items()
        if name not in ("dev", "test")
        for dep in group
    }
    assert len(optional) == len(extras), (tool.name, optional, sorted(extras))
