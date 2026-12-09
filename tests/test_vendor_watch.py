"""The vendored Mermaid version must match the Dependabot watch manifest."""

import json
import re
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
MANIFEST = ROOT / ".github" / "vendor-watch" / "mermaid" / "package.json"
VENDOR_README = (
    ROOT
    / "plugins"
    / "personal-plugin"
    / "skills"
    / "document-repo"
    / "templates"
    / "explorer"
    / "vendor"
    / "README.md"
)


def _upgrade_steps(text: str) -> str:
    lines = text.splitlines()
    for i, line in enumerate(lines):
        if line.startswith("upgrade:") or line.endswith("To"):
            return "\n".join(lines[i:])
    return "\n".join(lines)


def test_vendored_mermaid_matches_watch_manifest():
    readme = VENDOR_README.read_text(encoding="utf-8")
    found = re.search(r"mermaid@(\d+\.\d+\.\d+)", readme)
    assert found, f"no mermaid@X.Y.Z in {VENDOR_README}"
    vendored = found.group(1)
    watched = json.loads(MANIFEST.read_text(encoding="utf-8"))["dependencies"]["mermaid"]
    assert watched == vendored, (
        f"{MANIFEST.relative_to(ROOT)} watches mermaid {watched} but "
        f"{VENDOR_README.relative_to(ROOT)} records {vendored}.\n"
        "Upgrade steps from the vendored README:\n" + _upgrade_steps(readme)
    )
