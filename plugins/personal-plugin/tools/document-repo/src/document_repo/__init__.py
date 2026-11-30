"""Mechanical helpers for the document-repo skill.

The skill does the judgement work (reading code, writing prose). This package
does every step that must be exact and testable: listing files, proving that
an edit only added comments, validating the project model, and building the
explorer's data files.

Two version numbers, for two questions:

- ``CONTRACT_VERSION`` answers "does this tool match the skill text that is driving it?". It is an
  integer, bumped whenever anything the skill depends on changes: a stdout JSON key set, a
  status or exit code, a stderr fragment the skill matches, or a flag the skill passes. The
  skill's SKILL.md states the number it was written against and stops on any other
  (``--version --expect-contract N``). Bumping it means updating that number and the key sets the
  references restate; ``tests/test_contract.py`` checks both against what the tool emits.
- ``__version__`` answers "which build is this?". It is the version of the plugin the package
  ships in, read from ``.claude-plugin/plugin.json`` beside the package, so it moves with every
  ``/bump-version`` and needs no separate bump. ``"unknown"`` when the package runs outside the
  plugin tree.
"""

from __future__ import annotations

import json
from pathlib import Path

#: The tool/skill contract. Bump on any change to an output key set, status, exit code, matched
#: stderr fragment or skill-facing flag; then update SKILL.md's "Tool contract" number.
CONTRACT_VERSION = 2

#: ``plugins/personal-plugin/.claude-plugin/plugin.json`` from
#: ``plugins/personal-plugin/tools/document-repo/src/document_repo/__init__.py``.
PLUGIN_MANIFEST = Path(__file__).resolve().parents[4] / ".claude-plugin" / "plugin.json"


def _plugin_version(manifest: Path = PLUGIN_MANIFEST) -> str:
    """The ``version`` in the plugin's ``plugin.json``, or ``"unknown"`` when it cannot be read."""
    try:
        version = json.loads(manifest.read_text(encoding="utf-8")).get("version")
    except (OSError, ValueError, AttributeError):
        return "unknown"
    return version if isinstance(version, str) and version else "unknown"


__version__ = _plugin_version()
