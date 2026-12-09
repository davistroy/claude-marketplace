"""Tests for the GitHub adapter, entirely mocking `subprocess.run`.

No live `gh` calls: every test installs a fake router keyed on the argv gh
would receive and returns recorded JSON, mirroring real `gh issue list
--json ...` output shapes.
"""

from __future__ import annotations

import json
import os
import subprocess
from typing import Any, Callable

import pytest

from task_sync.providers import github
from task_sync.providers.github import GithubProvider

_ISSUE_FIXTURE = {
    "number": 42,
    "title": "Fix the thing",
    "body": "Some body text",
    "state": "OPEN",
    "updatedAt": "2026-07-10T12:00:00Z",
    "closedAt": None,
    "labels": [{"name": "bug"}, {"name": "status/todo"}],
    "milestone": {"title": "v1.0"},
}

_CLOSED_ISSUE_FIXTURE = {
    "number": 43,
    "title": "Old bug",
    "body": "",
    "state": "CLOSED",
    "updatedAt": "2026-06-01T00:00:00Z",
    "closedAt": "2026-06-15T00:00:00Z",
    "labels": [],
    "milestone": None,
}

# REST `/repos/{repo}/issues` shapes (snake_case timestamps, no PR key for a
# plain issue) used by the 4.6 pagination tests below. Distinct from
# `_ISSUE_FIXTURE`/`_CLOSED_ISSUE_FIXTURE` above, which are `gh issue view
# --json`-shaped (camelCase) and still exercise `_view`-backed paths
# (create/update) untouched by 4.6.
_REST_ISSUE_ITEM_1 = {
    "number": 42,
    "title": "Fix the thing",
    "body": "Some body text",
    "state": "open",
    "updated_at": "2026-07-10T12:00:00Z",
    "closed_at": None,
    "labels": [{"name": "bug"}, {"name": "status/todo"}],
    "milestone": {"title": "v1.0"},
}

_REST_ISSUE_ITEM_2 = {
    "number": 43,
    "title": "Old bug",
    "body": "",
    "state": "closed",
    "updated_at": "2026-06-01T00:00:00Z",
    "closed_at": "2026-06-15T00:00:00Z",
    "labels": [],
    "milestone": None,
}

# A pull request as the REST `/issues` endpoint returns it: same shape as a
# plain issue plus a `pull_request` key. Must never be adopted as a task.
_REST_PR_ITEM = {
    "number": 99,
    "title": "Some PR",
    "body": "",
    "state": "open",
    "updated_at": "2026-07-01T00:00:00Z",
    "closed_at": None,
    "labels": [],
    "milestone": None,
    "pull_request": {"url": "https://api.github.com/repos/owner/repo/pulls/99"},
}

_ISSUES_API_URL = "repos/owner/repo/issues?state=all&per_page=100"


class FakeCompletedProcess:
    def __init__(self, stdout: str = "", stderr: str = "", returncode: int = 0) -> None:
        self.stdout = stdout
        self.stderr = stderr
        self.returncode = returncode


class FakeGh:
    """Routes fake `subprocess.run(["gh", *args], ...)` calls to canned responses."""

    def __init__(self) -> None:
        self.calls: list[list[str]] = []
        self.kwargs: list[dict[str, Any]] = []
        self.routes: dict[tuple[str, ...], Callable[[list[str]], FakeCompletedProcess]] = {}

    def route(
        self,
        prefix: tuple[str, ...],
        handler: Callable[[list[str]], FakeCompletedProcess],
    ) -> None:
        self.routes[prefix] = handler

    def __call__(self, argv: list[str], **kwargs: Any) -> FakeCompletedProcess:
        args = argv[1:]  # drop "gh"
        self.calls.append(args)
        self.kwargs.append(kwargs)
        for prefix, handler in self.routes.items():
            if tuple(args[: len(prefix)]) == prefix:
                return handler(args)
        raise AssertionError(f"no fake route for gh {' '.join(args)}")


@pytest.fixture
def fake_gh(monkeypatch: pytest.MonkeyPatch) -> FakeGh:
    fake = FakeGh()
    monkeypatch.setattr(subprocess, "run", fake)
    return fake


def _json_ok(data: Any) -> FakeCompletedProcess:
    return FakeCompletedProcess(stdout=json.dumps(data))


def test_list_issues_returns_normalized_issues(fake_gh: FakeGh) -> None:
    """Normal case: real gh 2.45.0 (confirmed 2026-07-29 against the live
    API, `gh api "repos/{repo}/issues?...&per_page=N" --paginate`) merges
    every page into one array by the time it hits stdout -- this is that
    shape.
    """
    blob = json.dumps([_REST_ISSUE_ITEM_1, _REST_ISSUE_ITEM_2])
    fake_gh.route(("api", _ISSUES_API_URL), lambda args: FakeCompletedProcess(stdout=blob))

    provider = GithubProvider("owner/repo")
    issues = provider.list_issues(state="all")

    assert len(issues) == 2
    assert issues[0].number == 42
    assert issues[0].state == "open"
    assert issues[0].labels == ["bug", "status/todo"]
    assert issues[0].milestone == "v1.0"
    assert issues[0].updated_at.tzinfo is not None
    assert issues[1].state == "closed"
    assert issues[1].closed_at is not None
    assert issues[1].milestone is None

    list_call = next(c for c in fake_gh.calls if c[:2] == ["api", _ISSUES_API_URL])
    assert "--paginate" in list_call


def test_list_issues_paginates_across_concatenated_blobs(fake_gh: FakeGh) -> None:
    """Fixture is two `[...]` blobs concatenated with NO separator -- the
    real `gh api --paginate` failure mode a plain `json.loads` cannot
    survive (#212's mode verbatim). A pre-merged array would pass even a
    naive `json.loads` and prove nothing about the fix.
    """
    blob = json.dumps([_REST_ISSUE_ITEM_1]) + json.dumps([_REST_ISSUE_ITEM_2])
    assert "][" in blob, "fixture must be two concatenated blobs, not a merged array"
    fake_gh.route(("api", _ISSUES_API_URL), lambda args: FakeCompletedProcess(stdout=blob))

    provider = GithubProvider("owner/repo")
    issues = provider.list_issues(state="all")

    assert [i.number for i in issues] == [42, 43]
    assert issues[0].milestone == "v1.0"
    assert issues[1].state == "closed"


def test_list_issues_filters_pull_requests(fake_gh: FakeGh) -> None:
    """REST `/issues` includes PRs (marked by a `pull_request` key); none
    may be adopted as a task. Mutation test: delete the `"pull_request" not
    in item` filter in `list_issues` and this goes red (3 issues instead of
    2, #99 included).
    """
    blob = json.dumps([_REST_ISSUE_ITEM_1, _REST_PR_ITEM, _REST_ISSUE_ITEM_2])
    fake_gh.route(("api", _ISSUES_API_URL), lambda args: FakeCompletedProcess(stdout=blob))

    provider = GithubProvider("owner/repo")
    issues = provider.list_issues(state="all")

    assert [i.number for i in issues] == [42, 43]


def test_list_issues_empty_repo_returns_empty_list(fake_gh: FakeGh) -> None:
    fake_gh.route(("api", _ISSUES_API_URL), lambda args: FakeCompletedProcess(stdout="[]"))
    provider = GithubProvider("owner/repo")
    assert provider.list_issues(state="all") == []


def test_raise_if_issue_fetch_saturated_still_raises() -> None:
    """4.5's guard, retained per 4.6 rather than deleted (see its
    docstring in github.py) -- no longer wired into `list_issues` since
    unbounded REST pagination has no fixed cap to saturate, but still
    covered and mutation-testable directly. Mutation test: comment out the
    `raise` in `_raise_if_issue_fetch_saturated` and this goes red.
    """
    saturated = [{"number": i} for i in range(1000)]
    with pytest.raises(RuntimeError, match="returned exactly the limit"):
        GithubProvider._raise_if_issue_fetch_saturated(saturated)


def test_raise_if_issue_fetch_saturated_noop_under_limit() -> None:
    GithubProvider._raise_if_issue_fetch_saturated([{"number": i} for i in range(999)])


def test_alias_rest_fields_maps_snake_case_to_camel_case() -> None:
    aliased = GithubProvider._alias_rest_fields(
        {"updated_at": "2026-01-01T00:00:00Z", "closed_at": None}
    )
    assert aliased["updatedAt"] == "2026-01-01T00:00:00Z"
    assert aliased["closedAt"] is None


def test_alias_rest_fields_is_noop_for_already_gh_cli_shaped_data() -> None:
    data = {"updatedAt": "x", "closedAt": None}
    assert GithubProvider._alias_rest_fields(data) is data


def test_parse_paginated_json_arrays_rejects_non_array_top_level() -> None:
    with pytest.raises(ValueError, match="expected a JSON array"):
        GithubProvider._parse_paginated_json_arrays(json.dumps({"not": "a list"}))


def test_parse_paginated_json_arrays_empty_text_returns_empty_list() -> None:
    assert GithubProvider._parse_paginated_json_arrays("") == []


def test_parse_paginated_json_arrays_whitespace_between_blobs() -> None:
    blob = json.dumps([_REST_ISSUE_ITEM_1]) + "\n" + json.dumps([_REST_ISSUE_ITEM_2])
    result = GithubProvider._parse_paginated_json_arrays(blob)
    assert len(result) == 2


def test_parse_paginated_json_arrays_trailing_whitespace_only() -> None:
    """Trailing whitespace after the last blob (e.g. gh's own newline)
    must not be mistaken for a third value to decode."""
    blob = json.dumps([_REST_ISSUE_ITEM_1]) + "\n"
    result = GithubProvider._parse_paginated_json_arrays(blob)
    assert len(result) == 1


def test_visibility_public(fake_gh: FakeGh) -> None:
    fake_gh.route(("repo", "view"), lambda args: _json_ok({"visibility": "PUBLIC"}))
    provider = GithubProvider("owner/repo")
    assert provider.visibility() == "public"


def test_visibility_private(fake_gh: FakeGh) -> None:
    fake_gh.route(("repo", "view"), lambda args: _json_ok({"visibility": "PRIVATE"}))
    provider = GithubProvider("owner/repo")
    assert provider.visibility() == "private"


def test_create_issue_creates_labels_and_returns_normalized_issue(fake_gh: FakeGh) -> None:
    def _milestones_route(args: list[str]) -> FakeCompletedProcess:
        if "-f" not in args:
            return _json_ok([])
        return FakeCompletedProcess(stdout="")

    fake_gh.route(("label", "list"), lambda args: _json_ok([{"name": "bug"}]))
    fake_gh.route(("label", "create"), lambda args: FakeCompletedProcess(stdout=""))
    fake_gh.route(("api", "repos/owner/repo/milestones"), _milestones_route)
    fake_gh.route(
        ("issue", "create"),
        lambda args: FakeCompletedProcess(stdout="https://github.com/owner/repo/issues/42\n"),
    )
    fake_gh.route(("issue", "view"), lambda args: _json_ok(_ISSUE_FIXTURE))

    provider = GithubProvider("owner/repo")
    issue = provider.create_issue(
        "Fix the thing", "Some body text", labels=["bug", "status/todo"], milestone="v1.0"
    )

    assert issue.number == 42
    assert issue.title == "Fix the thing"

    create_call = next(c for c in fake_gh.calls if c[:2] == ["issue", "create"])
    assert create_call.count("--label") == 2
    assert "--milestone" in create_call and "v1.0" in create_call

    # New label ("status/todo") was created since it wasn't in the existing list.
    label_create_calls = [c for c in fake_gh.calls if c[:2] == ["label", "create"]]
    assert any(c[2] == "status/todo" for c in label_create_calls)


def test_create_issue_raises_on_unparseable_output(fake_gh: FakeGh) -> None:
    fake_gh.route(("issue", "create"), lambda args: FakeCompletedProcess(stdout="not a url"))

    provider = GithubProvider("owner/repo")
    with pytest.raises(RuntimeError, match="could not parse issue number"):
        provider.create_issue("t", "b")


def test_update_issue_diffs_labels_and_edits(fake_gh: FakeGh) -> None:
    fake_gh.route(("label", "list"), lambda args: _json_ok([{"name": "bug"}, {"name": "wontfix"}]))
    fake_gh.route(
        ("issue", "view"),
        lambda args: _json_ok({**_ISSUE_FIXTURE, "labels": [{"name": "bug"}, {"name": "wontfix"}]}),
    )
    fake_gh.route(("issue", "edit"), lambda args: FakeCompletedProcess(stdout=""))

    provider = GithubProvider("owner/repo")
    issue = provider.update_issue(42, title="New title", labels=["bug"])

    assert issue.number == 42

    edit_call = next(c for c in fake_gh.calls if c[:2] == ["issue", "edit"])
    assert "--title" in edit_call and "New title" in edit_call
    assert "--remove-label" in edit_call and "wontfix" in edit_call
    # "bug" is already present, so it should not be re-added.
    add_label_indices = [i for i, v in enumerate(edit_call) if v == "--add-label"]
    assert not add_label_indices


def test_update_issue_clears_milestone(fake_gh: FakeGh) -> None:
    # The fixture HAS a milestone, so a clear is genuinely required. `gh issue
    # edit` has no --remove-milestone flag (#212), so the clear goes through the
    # REST API, where `-F` sends a real JSON null (`-f` would send the string
    # "null" and silently set the milestone to a bogus name).
    fake_gh.route(("issue", "view"), lambda args: _json_ok(_ISSUE_FIXTURE))
    fake_gh.route(("issue", "edit"), lambda args: FakeCompletedProcess(stdout=""))
    fake_gh.route(("api",), lambda args: FakeCompletedProcess(stdout="{}"))

    provider = GithubProvider("owner/repo")
    provider.update_issue(42, milestone=None)

    assert not any("--remove-milestone" in c for c in fake_gh.calls), (
        "--remove-milestone does not exist in gh; it aborts the whole edit"
    )
    api_call = next(c for c in fake_gh.calls if c[0] == "api")
    assert api_call == [
        "api",
        "repos/owner/repo/issues/42",
        "-X",
        "PATCH",
        "-F",
        "milestone=null",
    ]


def test_update_issue_does_not_touch_milestone_when_already_absent(fake_gh: FakeGh) -> None:
    # #212's actual crash: task_to_issue_fields ALWAYS emits `milestone`, so a
    # push of a task with no milestone asked gh to clear one that was never set.
    # Nothing to clear => no API call, and no `gh issue edit` at all.
    no_milestone = {**_ISSUE_FIXTURE, "milestone": None}
    fake_gh.route(("issue", "view"), lambda args: _json_ok(no_milestone))
    fake_gh.route(("issue", "edit"), lambda args: FakeCompletedProcess(stdout=""))
    fake_gh.route(("api",), lambda args: FakeCompletedProcess(stdout="{}"))

    provider = GithubProvider("owner/repo")
    provider.update_issue(42, milestone=None)

    assert not any(c[0] == "api" for c in fake_gh.calls), "nothing to clear -> no API call"
    assert all(c[:2] != ["issue", "edit"] for c in fake_gh.calls), (
        "a no-op milestone must not trigger an edit (spurious updated_at bump)"
    )


def test_update_issue_no_milestone_key_is_left_alone(fake_gh: FakeGh) -> None:
    # Omitting the key entirely must never be read as "clear it".
    fake_gh.route(("issue", "view"), lambda args: _json_ok(_ISSUE_FIXTURE))
    fake_gh.route(("issue", "edit"), lambda args: FakeCompletedProcess(stdout=""))
    fake_gh.route(("api",), lambda args: FakeCompletedProcess(stdout="{}"))

    provider = GithubProvider("owner/repo")
    provider.update_issue(42, title="New title")

    assert not any(c[0] == "api" for c in fake_gh.calls)
    edit_call = next(c for c in fake_gh.calls if c[:2] == ["issue", "edit"])
    assert "--milestone" not in edit_call


def test_update_issue_no_fields_still_returns_current_issue(fake_gh: FakeGh) -> None:
    fake_gh.route(("issue", "view"), lambda args: _json_ok(_ISSUE_FIXTURE))

    provider = GithubProvider("owner/repo")
    issue = provider.update_issue(42)

    assert issue.number == 42
    assert all(c[:2] != ["issue", "edit"] for c in fake_gh.calls)


def test_update_issue_state_calls_set_state(fake_gh: FakeGh) -> None:
    fake_gh.route(("issue", "close"), lambda args: FakeCompletedProcess(stdout=""))
    fake_gh.route(("issue", "view"), lambda args: _json_ok(_CLOSED_ISSUE_FIXTURE))

    provider = GithubProvider("owner/repo")
    issue = provider.update_issue(43, state="closed")

    assert issue.state == "closed"
    assert any(c[:2] == ["issue", "close"] for c in fake_gh.calls)


def test_set_state_open_reopens(fake_gh: FakeGh) -> None:
    fake_gh.route(("issue", "reopen"), lambda args: FakeCompletedProcess(stdout=""))
    provider = GithubProvider("owner/repo")
    provider.set_state(42, "open")
    assert any(c[:2] == ["issue", "reopen"] for c in fake_gh.calls)


def test_set_state_closed_closes(fake_gh: FakeGh) -> None:
    fake_gh.route(("issue", "close"), lambda args: FakeCompletedProcess(stdout=""))
    provider = GithubProvider("owner/repo")
    provider.set_state(42, "closed")
    assert any(c[:2] == ["issue", "close"] for c in fake_gh.calls)


def test_set_state_invalid_raises(fake_gh: FakeGh) -> None:
    provider = GithubProvider("owner/repo")
    with pytest.raises(ValueError, match="invalid state"):
        provider.set_state(42, "merged")


def test_ensure_labels_creates_only_missing(fake_gh: FakeGh) -> None:
    fake_gh.route(("label", "list"), lambda args: _json_ok([{"name": "bug"}]))
    fake_gh.route(("label", "create"), lambda args: FakeCompletedProcess(stdout=""))

    provider = GithubProvider("owner/repo")
    provider.ensure_labels(["bug", "priority/P1"])

    create_calls = [c for c in fake_gh.calls if c[:2] == ["label", "create"]]
    assert len(create_calls) == 1
    assert create_calls[0][2] == "priority/P1"


def test_ensure_labels_empty_is_noop(fake_gh: FakeGh) -> None:
    provider = GithubProvider("owner/repo")
    provider.ensure_labels([])
    assert fake_gh.calls == []


def test_ensure_labels_saturated_raises(fake_gh: FakeGh) -> None:
    """Mutation test: if the saturation guard is removed, this test fails."""
    # Generate exactly 1000 labels to simulate hitting the fetch limit
    saturated_data = [{"name": f"label-{i}"} for i in range(1000)]
    fake_gh.route(("label", "list"), lambda args: _json_ok(saturated_data))

    provider = GithubProvider("owner/repo")
    with pytest.raises(RuntimeError, match="returned exactly the limit"):
        provider.ensure_labels(["new-label"])


def test_ensure_milestone_creates_when_missing(fake_gh: FakeGh) -> None:
    fake_gh.route(
        ("api", "repos/owner/repo/milestones"),
        lambda args: _json_ok([]) if "-f" not in args else FakeCompletedProcess(stdout="{}"),
    )
    provider = GithubProvider("owner/repo")
    provider.ensure_milestone("v1.0")

    create_calls = [c for c in fake_gh.calls if "-f" in c]
    assert len(create_calls) == 1
    assert "title=v1.0" in create_calls[0]


def test_ensure_milestone_noop_when_present(fake_gh: FakeGh) -> None:
    fake_gh.route(
        ("api", "repos/owner/repo/milestones"),
        lambda args: _json_ok([{"title": "v1.0"}]),
    )
    provider = GithubProvider("owner/repo")
    provider.ensure_milestone("v1.0")

    create_calls = [c for c in fake_gh.calls if "-f" in c]
    assert create_calls == []


def test_run_raises_on_nonzero_exit(fake_gh: FakeGh) -> None:
    fake_gh.route(
        ("api", _ISSUES_API_URL), lambda args: FakeCompletedProcess(stderr="boom", returncode=1)
    )
    provider = GithubProvider("owner/repo")
    with pytest.raises(RuntimeError, match="boom"):
        provider.list_issues()


def test_run_raises_clear_error_when_gh_missing(monkeypatch: pytest.MonkeyPatch) -> None:
    def _raise_not_found(*args: Any, **kwargs: Any) -> Any:
        raise FileNotFoundError("gh not found")

    monkeypatch.setattr(subprocess, "run", _raise_not_found)
    provider = GithubProvider("owner/repo")
    with pytest.raises(RuntimeError, match="'gh' CLI was not found"):
        provider.list_issues()


def test_run_passes_timeout_stdin_and_prompt_disabled_env(
    fake_gh: FakeGh, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("TASK_SYNC_TEST_SENTINEL", "kept")
    fake_gh.route(("issue", "close"), lambda args: FakeCompletedProcess())
    GithubProvider("owner/repo").set_state(7, "closed")

    kwargs = fake_gh.kwargs[-1]
    assert kwargs["timeout"] == github._GH_TIMEOUT
    assert kwargs["stdin"] == subprocess.DEVNULL
    assert kwargs["env"]["GH_PROMPT_DISABLED"] == "1"
    # A copy of the environment, not a replacement for it.
    assert kwargs["env"]["TASK_SYNC_TEST_SENTINEL"] == "kept"
    assert "GH_PROMPT_DISABLED" not in os.environ


def test_list_issues_uses_the_longer_list_timeout(fake_gh: FakeGh) -> None:
    fake_gh.route(("api", _ISSUES_API_URL), lambda args: _json_ok([]))
    GithubProvider("owner/repo").list_issues()
    assert fake_gh.kwargs[-1]["timeout"] == github._GH_LIST_TIMEOUT
    assert github._GH_LIST_TIMEOUT > github._GH_TIMEOUT


def test_run_raises_replan_advice_on_timeout(monkeypatch: pytest.MonkeyPatch) -> None:
    def _raise_timeout(*args: Any, **kwargs: Any) -> Any:
        raise subprocess.TimeoutExpired(cmd="gh", timeout=kwargs["timeout"])

    monkeypatch.setattr(subprocess, "run", _raise_timeout)
    with pytest.raises(RuntimeError) as excinfo:
        GithubProvider("owner/repo").set_state(7, "closed")
    message = str(excinfo.value)
    assert message.startswith("gh issue timed out after ")
    assert f"{github._GH_TIMEOUT}s" in message
    assert "run sync --plan again before --apply" in message

    with pytest.raises(RuntimeError, match=f"after {github._GH_LIST_TIMEOUT}s"):
        GithubProvider("owner/repo").list_issues()
