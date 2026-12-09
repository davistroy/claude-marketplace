"""Redact detected secrets from any text that is about to be displayed.

Every path that prints task content (``sync --plan`` / ``--json``) must run
it through here first: a masked ``Finding.match_preview`` is useless if the
same secret is also echoed verbatim in a title or body field next to it.
Only *secret* categories are redacted; ordinary structural findings and
sensitive terms are the human's to review and are left readable.
"""

from __future__ import annotations

import re
from typing import Any

from task_sync.confidential.finding import preview
from task_sync.confidential.secrets import find_secrets

# A PEM header match covers only the BEGIN line; the key material follows it.
_PEM_END_RE = re.compile(r"-----END (?:[A-Z0-9]+ )*PRIVATE KEY-----")


def redact_secrets(text: str) -> str:
    """Return ``text`` with every detected secret replaced by its masked preview."""
    findings = find_secrets(text)
    if not findings:
        return text
    pieces: list[str] = []
    cursor = 0
    for finding in sorted(findings, key=lambda f: f.span):
        start, end = finding.span
        if finding.category == "secret.private_key":
            tail = _PEM_END_RE.search(text, end)
            end = tail.end() if tail else len(text)
        if start < cursor:
            continue  # nested inside an already-redacted span
        pieces.append(text[cursor:start])
        pieces.append(preview(text[start:end], mask=True))
        cursor = end
    pieces.append(text[cursor:])
    return "".join(pieces)


def redact_value(value: Any) -> Any:
    """Recursively redact secrets in every string of a JSON-shaped value.

    Dict keys are left alone (they are schema names, not task content).
    """
    if isinstance(value, str):
        return redact_secrets(value)
    if isinstance(value, dict):
        return {k: redact_value(v) for k, v in value.items()}
    if isinstance(value, list):
        return [redact_value(v) for v in value]
    return value
