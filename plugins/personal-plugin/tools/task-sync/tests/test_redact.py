"""A detected secret never reaches ``sync --plan`` output beyond a short prefix.

CodeQL alert #25 (``py/clear-text-logging-sensitive-data``): the plan printed
masked previews of 6+4 characters and, separately, the task title verbatim.
"""

from __future__ import annotations

import json
import subprocess
from pathlib import Path

import pytest

from conftest import MockProvider
from task_sync import store
from task_sync.__main__ import build_parser, run_sync
from task_sync.confidential.finding import preview
from task_sync.confidential.redact import redact_secrets, redact_value
from task_sync.models import Task, TaskList
from task_sync.providers.base import Issue, parse_aware_datetime

GHP = "ghp_" + "A1b2C3d4E5f6G7h8I9j0K1l2M3n4O5p6Q7r8"
BEARER_TAIL = "Zq9Xw8Vu7Ts6Rp5On4Ml3Kj2"
BEARER = "Bearer Qm1" + BEARER_TAIL
GENERIC_VALUE = "k8Jd92LmQp0Xz4Wn7Vb3"
GENERIC = f"api_key = {GENERIC_VALUE}"
PEM_BODY = "MIIEowIBAAKCAQEAu1SU1LfVLPHCozMxH2Mo4lgOEePzNm0tRgeLezV6ffAt0gun"
PEM = f"-----BEGIN RSA PRIVATE KEY-----\n{PEM_BODY}\n-----END RSA PRIVATE KEY-----"

# Anything beyond the leading prefix is a leak: the full secret, or its tail.
LEAKS = [
    GHP,
    GHP[-10:],
    GHP[4:],
    BEARER_TAIL,
    GENERIC_VALUE,
    GENERIC_VALUE[-8:],
    PEM_BODY,
]


def _repo(root: Path, tasklist: TaskList) -> Path:
    def git(*a: str) -> None:
        subprocess.run(["git", "-C", str(root), *a], check=True, capture_output=True)

    git("init")
    git("config", "user.email", "t@example.com")
    git("config", "user.name", "Test")
    path = root / "tasks.json"
    store.save(tasklist, path)
    git("add", "tasks.json")
    git("commit", "-m", "init")
    return path


def _run(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, *flags: str, issues=()) -> str:
    tasks = [
        Task(
            id="t-title",
            title=f"rotate {GHP} now",
            body=f"{BEARER} and {GENERIC}\n{PEM}",
            issue_number=None,
        ),
        Task(id="t-gen", title=f"deploy with {GENERIC}", body=f"token {GHP}", issue_number=None),
    ]
    path = _repo(tmp_path, TaskList(provider="github", repo="o/r", tasks=tasks))
    monkeypatch.setattr("task_sync.__main__.detect_provider", lambda r: ("github", "o/r"))
    args = build_parser().parse_args(
        ["sync", *flags, "--tasks", str(path), "--repo-root", str(tmp_path)]
    )
    return args, MockProvider(issues=list(issues)), path  # type: ignore[return-value]


@pytest.mark.parametrize("flags", [("--plan",), ("--plan", "--json"), ("--dry-run",)])
def test_plan_output_never_contains_secret_beyond_prefix(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
    flags: tuple[str, ...],
) -> None:
    args, provider, _ = _run(tmp_path, monkeypatch, *flags)  # type: ignore[misc]
    assert run_sync(args, provider=provider) == 0  # type: ignore[arg-type]
    captured = capsys.readouterr()
    out = captured.out + captured.err
    for leak in LEAKS:
        assert leak not in out, leak
    if "--json" in flags:
        payload = json.loads(out)
        titles = [f["title"] for f in payload["confidentiality_findings"]]
        assert any("ghp_… (40 chars)" in t for t in titles)
        previews = [
            f["preview"] for e in payload["confidentiality_findings"] for f in e["findings"]
        ]
        assert "ghp_… (40 chars)" in previews
        assert all(p.count("…") == 1 and p.endswith(" chars)") for p in previews if "(" in p)
        # Create fields (title/body) are redacted in the display form too.
        assert any("ghp_… (40 chars)" in c["fields"]["title"] for c in payload["creates"])


def test_plan_json_redacts_secret_in_pulled_remote_issue(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    issue = Issue(
        number=7,
        title=f"remote {GHP}",
        body=f"body {BEARER}",
        state="open",
        labels=[],
        milestone=None,
        updated_at=parse_aware_datetime("2026-01-01T00:00:00Z"),
        closed_at=None,
    )
    args, provider, _ = _run(tmp_path, monkeypatch, "--plan", "--json", issues=[issue])  # type: ignore[misc]
    assert run_sync(args, provider=provider) == 0  # type: ignore[arg-type]
    out = capsys.readouterr().out
    assert GHP not in out and BEARER_TAIL not in out
    assert "remote ghp_… (40 chars)" in out


def test_redaction_does_not_change_what_apply_would_send(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The display form is redacted; the plan's own fields stay raw for apply."""
    from task_sync.reconcile.plan import build_plan

    plan = build_plan([])
    from task_sync.reconcile.resolve import CreateAction

    plan.creates.append(CreateAction(task_id="x", fields={"title": GHP, "body": ""}))
    assert plan.creates[0].fields["title"] == GHP
    assert GHP not in plan.to_json()


def test_redact_secrets_unit() -> None:
    assert redact_secrets("nothing secret here") == "nothing secret here"
    assert redact_secrets(f"a {GHP} b") == "a ghp_… (40 chars) b"
    assert PEM_BODY not in redact_secrets(PEM)
    assert PEM_BODY not in redact_secrets(f"-----BEGIN PRIVATE KEY-----\n{PEM_BODY}")  # no END
    assert GENERIC_VALUE not in redact_secrets(GENERIC)
    assert redact_secrets(GENERIC).startswith("api_key = ")  # key name stays readable


def test_redact_value_walks_json_shapes_and_leaves_non_strings() -> None:
    value = {"a": [GHP, {"b": GHP}], "n": 3, "none": None, GHP: "key stays"}
    out = redact_value(value)
    assert out["a"][0] == "ghp_… (40 chars)" and out["a"][1]["b"] == "ghp_… (40 chars)"
    assert out["n"] == 3 and out["none"] is None
    assert GHP in out  # keys are schema names, not task content


def test_preview_never_reveals_tail_for_any_length() -> None:
    for n in range(0, 80):
        secret = "".join(chr(65 + (i * 7) % 26) for i in range(n))
        shown = preview(secret, mask=True)
        assert shown.endswith(f"({n} chars)")
        prefix = shown.split("…")[0]
        assert len(prefix) <= 4 and secret.startswith(prefix)
        assert len(prefix) <= n // 4
