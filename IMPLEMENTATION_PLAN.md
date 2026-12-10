# Implementation Plan

**Generated:** 2026-12-09 11:40:00
**Completed:** 2026-12-10
**Based On:** plan v15 — `/ultra-plan` over the 2026-12-09 `/prime` findings (Prime 1–11, listed in the appendix), action items A25, A27 and A31, and issues #243–#246. Design record and decisions: LAB_NOTEBOOK Entry 079 (D82, D83, D84). Prior plan v14 is archived at `docs/archive/IMPLEMENTATION_PLAN-v14.md`.
**Total Phases:** 8
**Estimated Total Effort:** ~5,400 LOC across ~90 files

---

## Executive Summary

Plan v15 closes every finding from the 2026-12-09 `/prime` report. Phases 1–3 make the repository's records and gates true again. The notebook, README, SECURITY.md and ADR-0013 state current facts. Eight merged branches are deleted. Ruff lints every file in `scripts/`. The version-bump rule stops blocking lockfile-only Dependabot PRs (D82) and starts covering `examples/` (D84). The 18 Dependabot PRs open on 2026-12-09 are merged or closed.

Phases 4–5 put a timeout on every subprocess and network call that can hang: `gh` and git in task-sync, `pdftoppm` in patternlib, the Anthropic clients in visual-explainer, and every git call in document-repo. Phases 6–7 finish the document-repo hardening that Entry 074 ordered. The backstop stops spawning 13–21 git processes per judged file (PERF-01..03). A tool-held run lock, a branch check and read-only analysis before the approval gate close SEC-04 and SR-02, with the tool contract going from 2 to 3. Phase 8 adds windows-latest legs for patternlib and document-repo and promotes the proven legs to required checks (D83).

Three findings share root causes, and each root cause is fixed once. The bump rule's path list caused both the Dependabot deadlock and the stale-`examples/` cache gap, so item 2.2 edits that list once. One git runner in document-repo carries the timeout (Phase 5), the process-count hook for the performance budget (Phase 6) and the hooks-off branch creation for the run lock (Phase 7). A timeout must never read as success: document-repo helpers that map any git failure to `None` would turn a timed-out `ls-tree` into "mode unchanged", so the runner raises and item 5.4 audits every caller.

---

## Plan Overview

The phases run in order. Phases 1–3 are cheap and remove noise, and Phase 2 must be on `main` before Phase 3 rebases Dependabot PRs, because the lockfile exemption (D82) lands in Phase 2. Phase 5 builds the git runner that Phases 6 and 7 extend, so the three document-repo phases run in that order. Phase 8 comes last because a check can become required only after it has passed on `main`.

**Phase count.** The approved summary had seven change sets. `/implement-plan` finds phases with `grep -E '^## Phase [0-9]+:'`, so a lettered sub-phase such as "Phase 4a" would be invisible to it. Change set 4 (timeouts) is therefore two phases: Phase 4 for task-sync, patternlib and visual-explainer, and Phase 5 for the document-repo runner. Phase 7 is not split, although it touches about 20 files: tool contract 3 and the skill text that checks for contract 3 must merge in one PR, or `main` holds a skill that refuses its own tool.

**Changes from the approved summary.** D82's lockfile exemption moved from change set 3 into item 2.2, next to D84, because both edit the same constant and the same self-test. Two root-cause guards were added: item 1.4 compares plugin descriptions between `plugin.json` and `marketplace.json`, and item 2.2 adds a root-CHANGELOG rule, because issue #244 exists only because nothing checks the root file.

### Phase protocol

Every phase follows these steps. Phase 3 differs only in step 5.

1. Start from a fresh `origin/main`: `git fetch origin && git switch -c <branch> origin/main`.
2. Write the LAB_NOTEBOOK entry (Objective, Hypothesis, Rollback Plan) before the first change (Rule 1). Log each result as it happens (Rule 2).
3. Any change under `plugins/<name>/` that `scripts/check_version_bump.py` does not exempt needs `/bump-version` and entries in the plugin CHANGELOG and the root CHANGELOG, in the same PR.
4. Commit, then run the phase's Definition of Done. The release-integrity row diffs committed refs, so it checks nothing useful before the commit.
5. Open one PR. Write `Closes #N` once for each issue number. Squash-merge after every required check passes. After the merge, check that each issue closed, and add the merged line (SHA, PR, date) to the notebook entry.

Tool test rows assume a virtual environment, created outside the repository tree, with that tool's `pip install -e ".[dev]"`. The `run.py` launcher refuses an interpreter inside the repository tree (ADR-0013), so a venv under the repo fails the launcher tests.

### Expected versions

The release numbers below are the expectation. Derive the real number from `origin/main` when each phase starts.

| Phase | personal-plugin | sewing |
|-------|-----------------|--------|
| 1 | 11.13.2 | — |
| 2 | — | — |
| 3 | 11.13.3 | 1.0.1 |
| 4 | 11.13.4 | 1.0.2 |
| 5 | 11.13.5 | — |
| 6 | 11.14.0 | — |
| 7 | 12.0.0 (MAJOR: contract 3, required `--run-dir`, narrowed tools; D44) | — |
| 8 | 12.0.1 if document-repo `src/` changes | 1.0.3 if the skill text changes |

### Owner actions (not work items)

These steps need the owner's account or hardware. `/implement-plan` records them and does not run them.

- **O1 (A31):** after installing `sewing@troys-plugins`, remove the separately installed `make-pattern@synced` plugin (path `~/.claude/plugins/synced/.../make-pattern`, a plugin synced from the claude.ai account), so one copy answers `/make-pattern`.
- **O2 (A27):** run `/document-repo` end to end on the Windows laptop.
- **O3 (A27):** decide whether retire's 9/10 counts. That score came from re-running only the Student and Grader on a `--phase docs` branch after a traps fix (Entry 070), not from a full skill run.

### Phase Summary Table

| Phase | Focus Area | Key Deliverables | Est. Complexity | Dependencies | Execution Mode |
|-------|------------|------------------|-----------------|--------------|----------------|
| 1 | Repo hygiene and documentation | Notebook baseline, 8 branches deleted, README/SECURITY/ADR-0013 fixes, description gate, issues #243 #244 #246 | S-M (~13 files, ~250 LOC) | None | Sequential |
| 2 | CI gates, bump rule, dependency watch | Ruff over `scripts/`, D82 + D84 + root-CHANGELOG rule, root config cleanup, Dependabot for task-sync and research-sse, Mermaid watch | M (~16 files, ~500 LOC) | Phase 1 | Sequential |
| 3 | Dependabot backlog | 18 PRs merged or closed, one pyproject release PR, visual-explainer dev lock clean, dev locks audited | M (~10 files, ~150 LOC plus lock churn) | Phase 2 | Sequential |
| 4 | Timeouts outside document-repo | Bounded `gh`, Gitea and git in task-sync; bounded `pdftoppm`; live visual-explainer client timeout | M (~18 files, ~500 LOC) | Phase 3 | Sequential |
| 5 | document-repo git runner | One runner with timeouts and process-tree kill; fail-closed verify; exit 2 on git failure | L (~17 files, ~900 LOC) | Phase 4 | Sequential |
| 6 | document-repo performance | Git-process budget test, batched attribute and backstop reads, one diff per judgment, size caps | L (~14 files, ~1,000 LOC) | Phase 5 | Sequential |
| 7 | document-repo run lock and read-only analysis | `begin`/`end`, writer guards, contract 3, reader agent, owner-approved commands, evals | L (~20 files, ~1,500 LOC) | Phase 6 | Sequential |
| 8 | Windows legs and required checks | patternlib and document-repo on windows-latest; 5 checks promoted (17 → 22) | L (~15 files, ~600 LOC) | Phase 7 (item 8.1 needs only Phase 3) | Sequential |

### Execution Hints

| Phase | Model Tier | Context Budget | Notes |
|-------|------------|----------------|-------|
| All (default) | `sonnet` | Standard | Per-item Model Tier fields take precedence |
| 3 | `sonnet` | Minimal | Operations on existing PRs; most steps are `gh` commands |
| 5 | `opus` | Extended | Items 5.1 and 5.4 set the fail-closed contract that Phases 6–7 build on |
| 6 | `opus` | Extended | Verifier internals; guard mutants must stay at 0 result-changing survivors |
| 7 | `opus` | Extended | Security design plus a breaking contract change across tool, skill and evals |
| 8 | `sonnet` | Extended | Item 8.2 is `opus`; the Windows port size is unknown (U3) |

### Milestones

| Milestone | Phases | Description |
|-----------|--------|-------------|
| Clean baseline | 1–3 | Records match `main`, every gate covers its files, the Dependabot queue is empty |
| No hangs | 4–5 | Every subprocess and network call in the bundled tools has a timeout, and a timeout fails closed |
| document-repo hardened | 6–7 | The backstop has a measured git-process budget; analysis before the gate is read-only; a tool-held lock guards every write |
| Windows and gates | 8 | patternlib and document-repo pass on windows-latest; 22 required checks |

<!-- BEGIN PHASES -->

---

## Phase 1: Repo hygiene and documentation accuracy

**Estimated Complexity:** S-M (~13 files, ~250 LOC)
**Dependencies:** None
**Execution Mode:** Sequential

### Goals

- LAB_NOTEBOOK's living sections match `main`.
- Only active branches remain on the remote and locally.
- README, SECURITY.md, ADR-0013 and `marketplace.json` state current facts, and a CI step keeps the plugin descriptions in agreement.
- Issues #243, #244 and #246 close.

### Work Items

#### 1.1 Refresh the LAB_NOTEBOOK living sections

**Status: COMPLETE 2026-12-09**
**Model Tier: sonnet**
**Requirement Refs:** Prime 1; A27
**Depends On:** None
**Files Affected:**
- `LAB_NOTEBOOK.md` (modify)

**Description:**

Entry 077 (PR #270) and Entry 078 (PR #278) have no merged line. The Current Baseline section still shows personal-plugin 11.13.0 and has no sewing 1.0.0, seven tools or 42 skills. Line 3 and the Prior Work paragraph say three plugins and 40 skills. Action item A27 is still open, but its acceptance half finished in November: Entry 070 records open-brain at 10/10 including `--update`, and retire at 9/10 after a traps fix. A27's Windows half is still open and moves to item 8.2 and owner action O2.

**Tasks:**

1. [ ] Add a merged line to Entry 077 and Entry 078. Take each SHA and date from `gh pr view <N> --json mergeCommit,mergedAt`, never from this plan.
2. [ ] Refresh Current Baseline from live sources: versions from each `plugin.json` and `marketplace.json`; component counts from `python3 scripts/update-readme.py` output; tool test counts from each tool's latest CI log or `pytest --collect-only -q`; required checks from `gh api repos/davistroy/claude-marketplace/branches/main/protection --jq '.required_status_checks.contexts'`; the open issue count from `gh issue list --state open`.
3. [ ] Correct line 3 and the Prior Work paragraph to four plugins and the derived skill count.
4. [ ] Rewrite the A27 row so it names only the Windows CI leg (item 8.2) and owner actions O2 and O3. Cite Entry 070 for the finished acceptance runs.
5. [ ] Under Entry 070's sentence that `feat/document-repo` is kept so commit IDs resolve, add that item 1.2 deletes the branch and that `refs/pull/265/head` keeps those commits reachable.

**Acceptance Criteria:**

- [ ] WHEN a reader compares Current Baseline with the `plugin.json` files THEN every version SHALL match.
- [ ] WHEN a reader opens Entry 077 or Entry 078 THEN the entry SHALL carry a merged line with SHA, PR number and date.
- [ ] WHEN a reader opens the A27 row THEN it SHALL name only the open Windows work.
- [ ] Corrections follow Rule 4: superseded text is struck through or annotated, never deleted.

**Notes:**

Phase 8 changes the required-check count again (17 → 22). Item 8.3 updates the baseline a second time.

---

#### 1.2 Delete merged branches after a content check

**Status: COMPLETE 2026-12-09**
**Model Tier: sonnet**
**Requirement Refs:** Prime 2
**Depends On:** None
**Files Affected:**
- `LAB_NOTEBOOK.md` (modify — record each tip SHA before deletion)

**Description:**

Eight branches hold work that is already on `main` through squash merges:

| Branch | Location | PR |
|--------|----------|----|
| `feat/document-repo` | remote | #265 |
| `fix/dependency-audit` | remote | #266 |
| `test/document-repo-explorer-browser` | remote | #270 |
| `claude/opus5-plugin-optimization-mf4ycb` | remote | #207 |
| `feature/close-the-loop-backlog` | local and remote | #236 |
| `fix/plan-identity-fingerprint` | local and remote | #237 |
| `investigate/232-loader-version-resolution` | local and remote | #239 |
| `plan/v14-remaining-backlog` | local and remote | #240 |

A remote branch deletion is hard to reverse, so each tip SHA goes into the notebook before any deletion.

**Tasks:**

1. [ ] `git fetch --prune origin`.
2. [ ] For each branch, confirm its PR with `gh pr list --head <branch> --state merged --json number,mergeCommit` and prove that every path the branch changed has the same content at the PR's merge commit (snippet in Notes). Stop and report any branch with a differing path.
3. [ ] Record a table of branch, tip SHA, PR, merge SHA and check result in the Phase 1 notebook entry.
4. [ ] Delete: `git push origin --delete <branch>` for remote copies; `git branch -D <branch>` for local copies (`-D` because a squash merge is not an ancestry merge).

**Acceptance Criteria:**

- [ ] WHEN a branch changed a path whose content differs at the PR's merge commit THEN the item SHALL stop for that branch and report the path.
- [ ] WHEN the item completes THEN `git ls-remote --heads origin` SHALL list none of the eight names.
- [ ] The notebook SHALL hold each tip SHA. Rollback is `git push origin <sha>:refs/heads/<branch>`.

**Notes:**

```bash
b=feat/document-repo; pr=265
tip=$(git rev-parse "origin/$b")
mc=$(gh pr view "$pr" --json mergeCommit --jq .mergeCommit.oid)
base=$(git merge-base "$mc^" "$tip")
git diff --name-only "$base" "$tip" | xargs -r git diff --quiet "$tip" "$mc" -- && echo "$b: content on main"
```

---

#### 1.3 Correct README, SECURITY.md and ADR-0013

**Status: COMPLETE 2026-12-09**
**Model Tier: sonnet**
**Requirement Refs:** Prime 6
**Depends On:** None
**Files Affected:**
- `README.md` (modify)
- `scripts/update-readme.py` (modify)
- `SECURITY.md` (modify)
- `docs/adr/0013-*.md` (modify)
- `CLAUDE.md` (modify only if the generator rewrites its lists)

**Description:**

The README Documentation list (near line 213) has no CONTRIBUTING.md link. The README structure tree has no personal-plugin `agents/` (10) or `hooks/` lines, and its slide-gen part (near line 184) omits `build-cfa-deck` and `references/`. README near line 210 says every bundled tool's tests run on Ubuntu and Windows; document-repo and patternlib run on Ubuntu only until Phase 8. The generator prints "**1 Skills:**" for sewing (`scripts/update-readme.py` near lines 239 and 247). SECURITY.md near line 357 lists three Dependabot tool directories (the real number is five plus the root actions entry), and near lines 361 and 365 it says "14 required checks" (the real number is 17). ADR-0013 near line 36 says "six bundled tools"; patternlib is the seventh.

**Tasks:**

1. [ ] README: add the CONTRIBUTING.md link; add `agents/` (10) and `hooks/` under personal-plugin and `build-cfa-deck` plus `references/` under slide-gen in the hand-written tree; state that document-repo and patternlib run on Ubuntu only.
2. [ ] `scripts/update-readme.py`: print "Command" and "Skill" when the count is 1. Run `python3 scripts/update-readme.py` and commit every file it rewrites.
3. [ ] SECURITY.md: list the Dependabot directories from `.github/dependabot.yml`; replace the required-check count and list with the live list from the protection API.
4. [ ] ADR-0013: "seven bundled tools", and name them.

**Acceptance Criteria:**

- [ ] WHEN `python3 scripts/update-readme.py --check` runs THEN it SHALL exit 0.
- [ ] WHEN a plugin has exactly one skill THEN the generated header SHALL read "**1 Skill:**".
- [ ] WHEN SECURITY.md is compared with the protection API THEN both SHALL list the same 17 checks.

**Notes:**

README tables and counts are generated. Edit only the hand-written tree and prose by hand. Item 2.4 and item 2.5 add Dependabot directories, and item 8.3 adds required checks; each of those items updates SECURITY.md again.

---

#### 1.4 Make the manifest descriptions agree and gate them

**Status: COMPLETE 2026-12-09**
**Model Tier: sonnet**
**Requirement Refs:** Prime 6 (slide-gen description); sewing showed the same drift
**Depends On:** None
**Files Affected:**
- `.claude-plugin/marketplace.json` (modify)
- `.github/workflows/validate.yml` (modify)

**Description:**

The slide-gen and sewing descriptions differ between each plugin's `plugin.json` and its `marketplace.json` entry. The drift exists because the step "Validate version synchronization" (validate.yml near line 193) compares only `version`. Changing `marketplace.json` needs no plugin bump; changing `plugin.json` would.

**Tasks:**

1. [ ] Copy each `plugin.json` description into its `marketplace.json` entry.
2. [ ] Extend the inline script of "Validate version synchronization" to compare `description` as well, and rename the step "Validate version and description synchronization". The job and its required check name stay the same (D28).
3. [ ] Negative-test the step locally: copy the inline script to a scratch file, run it against a temporary copy of the repo with one description changed (expect exit 1), then unchanged (expect exit 0). Log both runs.

**Acceptance Criteria:**

- [ ] WHEN a `plugin.json` description differs from its `marketplace.json` entry THEN the step SHALL exit 1 and name the plugin.
- [ ] WHEN every description agrees THEN the step SHALL exit 0.
- [ ] No file under `plugins/` changes.

**Notes:**

Add the check to the existing step, not a new job: a new job creates a new required-check name that must be coordinated with branch protection.

---

#### 1.5 Fix issues #243 and #246, add the missing CHANGELOG entry for #244, release

**Status: COMPLETE 2026-12-09**
**Model Tier: sonnet**
**Requirement Refs:** issues #243, #244, #246
**Depends On:** 1.3
**Files Affected:**
- `plugins/personal-plugin/skills/summarize-feedback/SKILL.md` (modify)
- `plugins/personal-plugin/references/templates/planning.md` (modify)
- `CHANGELOG.md` (modify)
- `plugins/personal-plugin/CHANGELOG.md` (modify)
- `plugins/personal-plugin/.claude-plugin/plugin.json` (modify)
- `.claude-plugin/marketplace.json` (modify)

**Description:**

Issue #243: summarize-feedback (near line 243) resolves its tool with `${CLAUDE_PLUGIN_ROOT:-$(find ~ ...)}`. Its `allowed-tools` grants only `Bash(python:*)` and `Bash(pip:*)`, so the `find` fallback is refused whenever `CLAUDE_PLUGIN_ROOT` is unset. CLAUDE.md forbids `find ~` for this purpose and gives the base-directory pattern instead. Issue #246: `references/templates/planning.md` (near line 27) puts `effort: high` into every planning command cast from it; an absent `effort:` already resolves to `high` (D67), so the line does nothing. Issue #244: the root CHANGELOG has no `slide-gen v1.4.0` entry; item 2.2 adds the guard that prevents a repeat.

**Tasks:**

1. [ ] Issue #243: replace the fallback with the pattern that `plugins/personal-plugin/skills/task-sync/SKILL.md` uses (near lines 36–43): read the loader's "Base directory for this skill" line, fall back to `${CLAUDE_PLUGIN_ROOT:+$CLAUDE_PLUGIN_ROOT/skills/summarize-feedback}`, stop with a message when neither resolves, and build the `run.py` path from the skill directory. Copy task-sync's `allowed-tools` grants for the commands the snippet runs.
2. [ ] Issue #246: delete the `effort: high` line from `planning.md`. Check that no test asserts the line.
3. [ ] Issue #244: add `## [slide-gen v1.4.0] - 2026-07-30` to the root CHANGELOG, in date order, with the content of `plugins/slide-gen/CHANGELOG.md`'s 1.4.0 entry.
4. [ ] `/bump-version personal-plugin patch`; fill the plugin and root CHANGELOG entries.
5. [ ] PR body: `Closes #243`, `Closes #244`, `Closes #246`, each on its own line.

**Acceptance Criteria:**

- [ ] WHEN `CLAUDE_PLUGIN_ROOT` is unset and the loader supplied the base directory THEN the summarize-feedback snippet SHALL find `run.py` without running `find`.
- [ ] WHEN neither source resolves THEN the snippet SHALL stop with a message.
- [ ] WHEN `planning.md` is read THEN it SHALL contain no `effort:` line.
- [ ] WHEN the PR merges THEN issues #243, #244 and #246 SHALL be closed (check each with `gh issue view`).

**Notes:**

The snippet lives in a skill body, so `check_python_invocations.py` and `check_injections.py` gate it. Do not write any dynamic-injection syntax into the skill while editing it (ADR-0011).

---

### Phase 1 Testing Requirements

- [ ] The description-sync step fails on a planted mismatch and passes without it (item 1.4, logged).
- [ ] The summarize-feedback snippet resolves the tool in a shell with `CLAUDE_PLUGIN_ROOT` unset (item 1.5).

### Phase 1 Completion Checklist

- [ ] All work items complete
- [ ] All tests passing
- [ ] Documentation updated
- [ ] No regressions introduced
- [ ] PR merged; issues #243, #244 and #246 closed; merged line in the notebook

### Definition of Done (Runnable)
<!-- BEGIN DOD -->

| Check | Command | Pass Criteria |
|-------|---------|---------------|
| Root tests | `pytest tests/ -v --tb=short` | Exit code 0 |
| README in sync | `python3 scripts/update-readme.py --check` | Exit code 0 |
| Eval mapping | `python3 scripts/check_eval_mapping.py` | Exit code 0 |
| Injection gate | `python3 scripts/check_injections.py` | Exit code 0 |
| Python invocations | `python3 scripts/check_python_invocations.py` | Exit code 0 |
| Skill budget | `python3 scripts/check_skill_budget.py` | Exit code 0 |
| Schema data | `python3 scripts/validate_schema_data.py` | Exit code 0 |
| Release integrity (after commit) | `git fetch origin && python3 scripts/check_version_bump.py --base origin/main` | Exit code 0 |
| Plugin manifests | `claude plugin validate --strict ./plugins/personal-plugin && claude plugin validate .` | Exit code 0 |
| Markdown (mirrors CI) | `npx markdownlint-cli@0.45.0 '**/*.md' --ignore 'node_modules/**' --ignore '.git/**' --ignore 'output/**' --ignore 'tests/fixtures/**'` | Exit code 0 |

<!-- END DOD -->

---

## Phase 2: CI gates, bump rule and dependency watch

**Estimated Complexity:** M (~16 files, ~500 LOC)
**Dependencies:** Phase 1
**Execution Mode:** Sequential

### Goals

- Ruff lints and format-checks every file in `scripts/`.
- The version-bump rule exempts lockfiles (D82), covers `examples/` (D84) and guards the root CHANGELOG.
- The root test configuration describes only the root tests.
- Dependabot watches task-sync, research-sse and the vendored Mermaid version.

### Work Items

#### 2.1 Lint and format all of scripts/ with ruff

**Status: COMPLETE 2026-12-09**
**Model Tier: haiku**
**Requirement Refs:** Prime 5 (ruff skips most of `scripts/`)
**Depends On:** None
**Files Affected:**
- `scripts/update-readme.py` (modify — format)
- `scripts/check_version_bump.py` (modify — format)
- `scripts/check_agent_models.py` (modify — format and wrap)
- `scripts/check_eval_mapping.py` (modify — format and wrap)
- `scripts/validate_schema_data.py` (modify — wrap)
- `.github/workflows/validate.yml` (modify)

**Description:**

The "Python Lint & Format" job (validate.yml near lines 261 and 265) lints one script, `scripts/check_python_invocations.py`. On 2026-12-09, `ruff check scripts/` reported 8 E501 findings (5 in `check_eval_mapping.py`, 2 in `check_agent_models.py`, 1 in `validate_schema_data.py`), and `ruff format --check scripts/` would rewrite 4 files (about 304 lines, 266 of them in `update-readme.py`).

**Tasks:**

1. [ ] `uvx ruff@0.14.10 format scripts/` (CI pins ruff 0.14.10).
2. [ ] Wrap each E501 line by hand. Take the current list from `uvx ruff@0.14.10 check scripts/`.
3. [ ] In both validate.yml commands, replace `scripts/check_python_invocations.py` with `scripts/`.
4. [ ] Prove that formatting changed no behavior: run each script's own check mode (`update-readme.py --check`, `check_version_bump.py --self-test`, `check_injections.py --self-test` where it exists, and the plain gate runs) before and after, and compare exit codes.
5. [ ] Commit the formatting on its own, so review can skip it.

**Acceptance Criteria:**

- [ ] WHEN the two CI ruff commands run THEN they SHALL cover every file under `scripts/` and exit 0.
- [ ] WHEN each gate script runs on the repository THEN its exit code SHALL equal its exit code before formatting.

**Notes:**

Escalate to sonnet if a wrap needs a logic change. Root `scripts/` is outside `plugins/`, so this item needs no version bump.

---

#### 2.2 Bump rule: exempt lockfiles, cover examples, guard the root CHANGELOG

**Status: COMPLETE 2026-12-09**
**Model Tier: sonnet**
**Requirement Refs:** D82, D84, A25, issue #244 (root cause)
**Depends On:** 2.1
**Files Affected:**
- `scripts/check_version_bump.py` (modify)
- `CONTRIBUTING.md` (modify)
- `.github/workflows/validate.yml` (modify — only if no CI job runs `--self-test`)

**Description:**

`EXEMPT_GLOBS` (near line 112) holds `tools/*/tests/**` and `examples/**`. Lockfiles are not exempt, so every pip Dependabot PR fails the required "Validate Plugins (official CLI)" check and cannot merge alone. Lockfiles change nothing an installed plugin runs: on 2026-12-09 no skill, reference, script or workflow installs from a `requirements*-lock.txt` file (grep over `plugins/` `*.md`, `*.py`, `*.sh`, `*.toml` and `.github/`); CI uses them only as `pip-audit` inputs. The opposite holds for `examples/`: the bpmn skills read `../examples/` at run time (`bpmn-generator/SKILL.md` near line 442, `bpmn-to-drawio/SKILL.md` near line 342), and plugin updates propagate only when the version string changes, so an exempt edit there never reaches an installed cache. Rule 2 checks only the per-plugin CHANGELOG, which is why the root CHANGELOG missed slide-gen 1.4.0 (issue #244).

**Tasks:**

1. [ ] Add `tools/*/requirements*-lock.txt` to `EXEMPT_GLOBS` and remove `examples/**`. Cite D82 and D84 in the comment.
2. [ ] Add Rule 3: when a plugin's version changes in the diff, the root `CHANGELOG.md` must gain a heading `## [<plugin> v<version>]`. Take the heading form from the existing root file (for example `## [sewing v1.0.0] - 2026-12-09`).
3. [ ] Extend `--self-test`. Its exemption fixtures are already generated from the constants (near line 536); add out-of-set neighbours that must still fire (`tools/x/pyproject.toml`, `tools/x/requirements.txt`), an `examples/` fixture that must now fire, and Rule 3 pass and fail fixtures.
4. [ ] Mutation-test the self-test: re-add `examples/**`, then remove the Rule 3 check; each mutation must make `--self-test` exit non-zero. Revert both.
5. [ ] CONTRIBUTING.md: state that an exempt path never reaches an installed cache, list each remaining exemption with the reason it is safe, and document Rule 3.
6. [ ] If no CI job runs `--self-test` (search `tests/` and both workflows), add it as a step in the "Validate Plugins (official CLI)" job, not a new job.

**Acceptance Criteria:**

- [ ] WHEN a diff changes only `plugins/<p>/tools/<t>/requirements-lock.txt` or `requirements-dev-lock.txt` THEN the checker SHALL pass without a version bump.
- [ ] WHEN a diff changes `plugins/<p>/tools/<t>/pyproject.toml` THEN the checker SHALL still require a bump.
- [ ] WHEN a diff changes a file under `plugins/<p>/examples/` THEN the checker SHALL require a bump.
- [ ] WHEN a plugin version changes and the root CHANGELOG lacks the matching heading THEN the checker SHALL exit non-zero and name the missing heading.
- [ ] `--self-test` exits 0, and each planted mutation makes it exit non-zero.

**Notes:**

Phase 3 depends on this item being on `main`: a Dependabot PR picks up the new rule only after `@dependabot rebase` creates a new merge ref.

---

#### 2.3 Reduce the root test and lint configuration to what is used

**Status: COMPLETE 2026-12-09**
**Model Tier: haiku**
**Requirement Refs:** Prime 5 (root testpaths, coverage floor, known-first-party)
**Depends On:** None
**Files Affected:**
- `pyproject.toml` (modify)
- `ruff.toml` (modify)
- `.github/workflows/test.yml` (modify)

**Description:**

The root `[tool.pytest.ini_options]` lists four tool test directories and four tool `src` paths, and sets `asyncio_mode` although pytest-asyncio is not installed in the root job. CI runs `pytest tests/`, which overrides `testpaths`, and the root tests import only the standard library, pytest, jsonschema and yaml. The root "Run Tests" job (test.yml near line 41) passes `--cov=. --cov-report=term-missing` with no coverage configuration, so it measures mostly the test files and enforces nothing. In `ruff.toml`, `known-first-party` (near line 36) lacks three packages, but `src` (near line 11) already decides first-party status: on 2026-12-09 an empty list produced zero import-order findings.

**Tasks:**

1. [ ] `pyproject.toml`: set `testpaths = ["tests"]`, delete the four `pythonpath` entries and `asyncio_mode`. Keep `addopts`, `markers` and the file patterns.
2. [ ] `test.yml` root "Run Tests" job: delete `--cov=. --cov-report=term-missing`, and delete `pytest-cov` from that job's install line if nothing else in the job uses it. The job name stays.
3. [ ] `ruff.toml`: delete the `known-first-party` list. Confirm with `uvx ruff@0.14.10 check --select I` over the CI paths that the findings stay at zero.

**Acceptance Criteria:**

- [ ] WHEN `pytest` runs with no path argument from the repository root THEN it SHALL collect only `tests/`.
- [ ] WHEN CI runs `pytest tests/` THEN the collected test count SHALL equal the count before the change.
- [ ] WHEN ruff runs with the CI paths THEN import-order findings SHALL stay at zero.
- [ ] Every required check name stays unchanged.

**Notes:**

A bare `pytest` at the root no longer needs numpy, OpenCV, reportlab, poppler or Playwright.

---

#### 2.4 Dependabot entries for task-sync and research-sse

**Status: COMPLETE 2026-12-09**
**Model Tier: haiku**
**Requirement Refs:** Prime 5 (audit gaps); investigation finding (E079)
**Depends On:** None
**Files Affected:**
- `.github/dependabot.yml` (modify)
- `SECURITY.md` (modify)

**Description:**

`.github/dependabot.yml` watches five pip directories and the GitHub Actions. task-sync and research-sse have audited lockfiles but no Dependabot entry, so nothing proposes their updates.

**Tasks:**

1. [ ] Add two `package-ecosystem: pip` blocks shaped like the document-repo block (near line 65): directories `/plugins/personal-plugin/tools/task-sync` and `/plugins/personal-plugin/tools/research-sse`, prefixes `deps(task-sync)` and `deps(research-sse)`, the same weekly schedule and minor-patch group naming.
2. [ ] Add both directories to SECURITY.md's Dependabot list.
3. [ ] Parse the file: `python3 -I -c "import sys, yaml; yaml.safe_load(open(sys.argv[1]))" .github/dependabot.yml`.

**Acceptance Criteria:**

- [ ] WHEN the YAML parser reads `.github/dependabot.yml` THEN it SHALL succeed.
- [ ] WHEN Dependabot next runs and updates exist THEN it SHALL open PRs with the two new prefixes.

**Notes:**

After item 2.2, a PR that changes only lockfiles merges without a version bump.

---

#### 2.5 Watch the vendored Mermaid version

**Status: COMPLETE 2026-12-09**
**Model Tier: sonnet**
**Requirement Refs:** Prime 8; D75, D80
**Depends On:** 2.4
**Files Affected:**
- `.github/vendor-watch/mermaid/package.json` (create)
- `.github/vendor-watch/mermaid/README.md` (create)
- `.github/dependabot.yml` (modify)
- `tests/test_vendor_watch.py` (create)
- `SECURITY.md` (modify)

**Description:**

`skills/document-repo/templates/explorer/vendor/mermaid.min.js` is pinned at 11.17.2: `vendor/README.md` records the version (line 5), the sha256 (line 7) and the upgrade steps (line 10). Nothing alerts on a new release or an advisory. A manifest that Dependabot reads gives both version PRs and security alerts. The manifest must live outside `templates/explorer/`, because `build.py` (near line 633) copies that tree into every repository the tool documents.

**Tasks:**

1. [ ] Create `package.json` with `{"private": true, "dependencies": {"mermaid": "11.17.2"}}`.
2. [ ] Create a README in that directory: why the manifest exists, and that an upgrade follows `vendor/README.md`'s upgrade line and must re-run the explorer browser test (the sanitizer allow list from D80 and Entry 077).
3. [ ] Add a Dependabot entry: `package-ecosystem: npm`, directory `/.github/vendor-watch/mermaid`, weekly, prefix `deps(mermaid-watch)`.
4. [ ] Create `tests/test_vendor_watch.py`: read the manifest version and the `mermaid@X.Y.Z` string from the vendored README, assert they are equal, and print the upgrade steps on failure.
5. [ ] Negative-test: set the manifest to 11.17.3 (expect a failure), then revert (expect a pass). Log both.
6. [ ] Add the npm watch to SECURITY.md's Dependabot list.

**Acceptance Criteria:**

- [ ] WHEN the manifest version differs from the vendored README version THEN `pytest tests/test_vendor_watch.py` SHALL fail and print the upgrade steps.
- [ ] WHEN the two versions match THEN the test SHALL pass.
- [ ] No file under `plugins/` changes.

**Notes:**

A Dependabot PR that raises the manifest version turns the root tests red until someone re-vendors the file and re-runs the browser test. That red check is the alarm. See U1 for the lockfile question.

---

### Phase 2 Testing Requirements

- [ ] `check_version_bump.py --self-test` passes, and two planted mutations fail it (item 2.2).
- [ ] `tests/test_vendor_watch.py` fails on a planted version mismatch (item 2.5).
- [ ] Every gate script gives the same result before and after formatting (item 2.1).

### Phase 2 Completion Checklist

- [ ] All work items complete
- [ ] All tests passing
- [ ] CONTRIBUTING.md and SECURITY.md updated
- [ ] No regressions introduced
- [ ] PR merged; merged line in the notebook; A25 closed

### Definition of Done (Runnable)
<!-- BEGIN DOD -->

| Check | Command | Pass Criteria |
|-------|---------|---------------|
| Root tests | `pytest tests/ -v --tb=short` | Exit code 0 |
| Bump checker self-test | `python3 scripts/check_version_bump.py --self-test` | Exit code 0 |
| Release integrity (after commit) | `git fetch origin && python3 scripts/check_version_bump.py --base origin/main` | Exit code 0 |
| No plugin change | `git diff --quiet origin/main -- plugins/` | Exit code 0 |
| Ruff lint (new CI paths) | `uvx ruff@0.14.10 check plugins/*/tools/*/src/ plugins/*/tools/*/tests/ tests/ plugins/*/tools/*/run.py scripts/` | Exit code 0 |
| Ruff format (new CI paths) | `uvx ruff@0.14.10 format --check plugins/*/tools/*/src/ plugins/*/tools/*/tests/ tests/ plugins/*/tools/*/run.py scripts/` | Exit code 0 |
| README in sync | `python3 scripts/update-readme.py --check` | Exit code 0 |
| Eval mapping | `python3 scripts/check_eval_mapping.py` | Exit code 0 |
| Injection gate | `python3 scripts/check_injections.py` | Exit code 0 |
| Markdown (mirrors CI) | `npx markdownlint-cli@0.45.0 '**/*.md' --ignore 'node_modules/**' --ignore '.git/**' --ignore 'output/**' --ignore 'tests/fixtures/**'` | Exit code 0 |

<!-- END DOD -->

---

## Phase 3: Dependabot backlog

**Estimated Complexity:** M (~10 files, ~150 LOC plus lock churn)
**Dependencies:** Phase 2
**Execution Mode:** Sequential

### Goals

- None of the 18 Dependabot PRs open on 2026-12-09 is still open.
- PRs that change only lockfiles or workflows merge without hand edits.
- PRs that change a `pyproject.toml` ship in one release PR with version bumps.
- The visual-explainer dev lock has no known-vulnerable pins, and CI audits both dev locks and document-repo's dev extra.

### Work Items

#### 3.1 Close superseded and wrong Dependabot PRs

**Status: COMPLETE 2026-12-09**
**Model Tier: haiku**
**Requirement Refs:** Prime 4
**Depends On:** None
**Files Affected:**
- None (GitHub PR state only)

**Description:**

Seven PRs should not merge:

| PR | Reason |
|----|--------|
| #249 | cryptography 49 → 50.0.0 conflicts; `main`'s runtime lock already has 50.0.2; item 3.5 regenerates the dev lock |
| #259 | anyio; replaced by the visual-explainer group #276 |
| #261 | urllib3; replaced by #276 |
| #271 | black (visual-explainer dev lock); replaced by #276 |
| #272 | certifi; would downgrade the runtime lock from 2026.11.20 to 2026.10.18 |
| #273 | pyasn1; replaced by #276 |
| #274 | black (bpmn2drawio dev lock); replaced by the bpmn2drawio group #275 |

**Tasks:**

1. [ ] Close each PR with `gh pr close <N> --comment "<reason from the table>"`.

**Acceptance Criteria:**

- [ ] WHEN `gh pr list --author app/dependabot --state open` runs THEN none of the seven numbers SHALL appear.

**Notes:**

Before closing #272, confirm the downgrade with `gh pr diff 272`. If Dependabot later proposes a newer certifi, that PR follows item 3.2.

---

#### 3.2 Merge the lockfile and workflow PRs in order

**Status: COMPLETE 2026-12-09**
**Model Tier: sonnet**
**Requirement Refs:** Prime 4; D25
**Depends On:** 3.1
**Files Affected:**
- `plugins/personal-plugin/tools/feedback-docx-generator/requirements-lock.txt` (via #253)
- `plugins/bpmn-plugin/tools/bpmn2drawio/requirements-lock.txt`, `requirements-dev-lock.txt` (via #275)
- `plugins/personal-plugin/tools/visual-explainer/requirements-lock.txt`, `requirements-dev-lock.txt` (via #276)
- `.github/workflows/test.yml`, `.github/workflows/validate.yml` (via #262)

**Description:**

These PRs change only lockfiles or workflow pins, so after item 2.2 they pass release integrity without a bump. Their earlier check runs used the old rule; a re-run reuses the old merge ref, so each PR needs `@dependabot rebase` to pick up the new rule. Branch protection has `strict=false`, so a merge does not force the others to rebase, but lockfile overlaps can still conflict, which sets the order.

**Tasks:**

1. [ ] In this order, for #262, #253, #275 and #276: comment `@dependabot rebase`; wait until `gh pr checks <N> --required` reports every required check passing; `gh pr merge <N> --squash`.
2. [ ] Before merging #276, confirm the pydantic lockstep (D25): the pydantic-core version in the lock must equal the exact `pydantic-core==` requirement of the locked pydantic version on PyPI (`curl -s https://pypi.org/pypi/pydantic/<version>/json`, field `info.requires_dist`).
3. [ ] Re-list open Dependabot PRs. Apply the same rule to any new PR: lockfile-only or workflow-only PRs merge here; PRs that change a `pyproject.toml` go to item 3.4.

**Acceptance Criteria:**

- [ ] WHEN each of the four PRs merges THEN every required check SHALL have passed on its final head.
- [ ] WHEN #276 merges THEN the locked pydantic-core version SHALL equal the version that the locked pydantic requires.

**Notes:**

Expect #276 to replace the visual-explainer pins that #259, #261, #271 and #273 proposed.

---

#### 3.3 Move to actions/setup-python v7 (#177)

**Status: COMPLETE 2026-12-09**
**Model Tier: sonnet**
**Requirement Refs:** Prime 4
**Depends On:** 3.2
**Files Affected:**
- `.github/workflows/test.yml` (via #177)
- `.github/workflows/validate.yml` (via #177)

**Description:**

PR #177 moves `actions/setup-python` from 6.3.0 to 7.0.0 but updates 10 of the 12 pins; the jobs added since keep v6.3.0, and auto-rebase stopped after 30 days. The v7 release notes list a move to ESM, removal of the `pip-install` input, @actions/cache 6.2.0 and a manifest-fetch retry. Every use in this repository passes only `python-version` and `cache: 'pip'`.

**Tasks:**

1. [ ] Comment `@dependabot recreate` on #177.
2. [ ] On the recreated head, count the pins: every `actions/setup-python@` line in both workflows must carry the v7 SHA (compare `git grep -c "actions/setup-python@"` against the count of the new SHA).
3. [ ] Read the v7 release notes again for anything that touches `python-version` or `cache`.
4. [ ] Merge after every required check passes.

**Acceptance Criteria:**

- [ ] WHEN #177 merges THEN every `actions/setup-python@` use in `.github/workflows/` SHALL carry the v7 SHA.
- [ ] WHEN the next run on `main` completes THEN every job SHALL have set up its Python.

---

#### 3.4 Release the pyproject updates in one PR

**Status: COMPLETE 2026-12-09**
**Model Tier: sonnet**
**Requirement Refs:** Prime 4
**Depends On:** 3.2
**Files Affected:**
- `plugins/personal-plugin/tools/document-repo/pyproject.toml` (modify — from #277)
- `plugins/sewing/tools/patternlib/pyproject.toml` (modify — from #279–#283)
- `plugins/personal-plugin/.claude-plugin/plugin.json`, `plugins/sewing/.claude-plugin/plugin.json` (modify)
- `.claude-plugin/marketplace.json` (modify)
- `plugins/personal-plugin/CHANGELOG.md`, `plugins/sewing/CHANGELOG.md`, `CHANGELOG.md` (modify)

**Description:**

Six PRs change a `pyproject.toml`, which stays bump-worthy after item 2.2 because its ranges decide what users install: #277 raises document-repo's dev pin of playwright to 1.65.3, and #279–#283 raise patternlib's dev minimums for mypy, pytest, setuptools, pytest-xdist and pytest-cov (four are major versions). #279, #280, #282 and #283 edit neighbouring lines of one list, so merging them one by one would force repeated rebases.

**Tasks:**

1. [ ] On one branch, apply each PR's change (`gh pr diff <N> | git apply`, or edit the lines by hand).
2. [ ] Run the document-repo and patternlib suites and their mypy steps with the new versions installed. A failure from a major version is a finding: fix the test or hold that one raise back, and log which.
3. [ ] `/bump-version personal-plugin patch` and `/bump-version sewing patch`; fill the plugin and root CHANGELOG entries (Rule 3 from item 2.2 checks the root headings).
4. [ ] After the release PR merges, close #277 and #279–#283 with a comment naming the release PR.

**Acceptance Criteria:**

- [ ] WHEN the release PR's CI runs THEN release integrity, the document-repo job and the patternlib job SHALL pass.
- [ ] WHEN the release PR merges THEN #277 and #279–#283 SHALL be closed with a pointer to it.

**Notes:**

Items 3.4 and 3.5 share one branch and one PR.

---

#### 3.5 Clean the visual-explainer dev lock and audit every dev dependency

**Status: COMPLETE 2026-12-09**
**Model Tier: sonnet**
**Requirement Refs:** Prime 5 (pip-audit gaps); investigation finding (E079)
**Depends On:** 3.2
**Files Affected:**
- `plugins/personal-plugin/tools/visual-explainer/requirements-dev-lock.txt` (regenerate)
- `.github/workflows/test.yml` (modify — "Dependency Security Audit" job)

**Description:**

PR #266 fixed visual-explainer's runtime lock only. The dev lock still pins cryptography 49.0.0 (PYSEC-2026-3552) and anyio 4.14.1. The audit job (test.yml near lines 464–469) audits the six runtime locks and neither dev lock. document-repo has no lock: its runtime is the standard library, but its dev extra pins Playwright.

**Tasks:**

1. [ ] Regenerate the dev lock with the command recorded in its header, with `--upgrade` and Python 3.11 as the target (uv otherwise keeps existing pins).
2. [ ] Run `pip-audit --requirement` on both dev locks (bpmn2drawio and visual-explainer) until both are clean.
3. [ ] Add both dev locks to the audit job.
4. [ ] For document-repo, add a step to the same job that compiles the dev extra to a temporary requirements file (`uv pip compile`, as the existing locks are made) and runs `pip-audit --requirement` on it. Commit no lock.

**Acceptance Criteria:**

- [ ] WHEN the audit job runs THEN it SHALL audit 8 tracked lockfiles plus document-repo's compiled dev extra, and pass.
- [ ] WHEN the regenerated dev lock is read THEN cryptography SHALL be 50.0.2 or later.

**Notes:**

The lockfile regeneration needs no bump (D82).

---

### Phase 3 Testing Requirements

- [ ] Every merged Dependabot PR passed all required checks on its final head.
- [ ] `pip-audit` is clean on every tracked lockfile.

### Phase 3 Completion Checklist

- [ ] All work items complete
- [ ] All tests passing
- [ ] No regressions introduced
- [ ] Release PR merged; merged line in the notebook

### Definition of Done (Runnable)
<!-- BEGIN DOD -->

| Check | Command | Pass Criteria |
|-------|---------|---------------|
| Dependabot queue | `gh pr list --author app/dependabot --state open --json number --jq '[.[].number]'` | None of 177, 249, 253, 259, 261, 262, 271–277, 279–283 |
| Audit every lockfile | `(for f in $(git ls-files 'plugins/*/tools/*/requirements*-lock.txt'); do pip-audit --requirement "$f" && continue; exit 1; done)` | Exit code 0 |
| document-repo suite | `cd plugins/personal-plugin/tools/document-repo && pytest tests/ -v -n auto --cov=document_repo --cov-branch --cov-report=term-missing && mypy src/ --ignore-missing-imports` | Exit code 0 (coverage floor 90 from pyproject) |
| patternlib suite | `cd plugins/sewing/tools/patternlib && pytest tests/ -v -n auto --cov=patternlib --cov-branch --cov-report=term-missing && mypy src/ --ignore-missing-imports` | Exit code 0 (coverage floor 90) |
| Release integrity (after commit) | `git fetch origin && python3 scripts/check_version_bump.py --base origin/main` | Exit code 0 |
| Plugin manifests | `claude plugin validate --strict ./plugins/personal-plugin && claude plugin validate --strict ./plugins/sewing && claude plugin validate .` | Exit code 0 |
| Markdown (mirrors CI) | `npx markdownlint-cli@0.45.0 '**/*.md' --ignore 'node_modules/**' --ignore '.git/**' --ignore 'output/**' --ignore 'tests/fixtures/**'` | Exit code 0 |

<!-- END DOD -->

---

## Phase 4: Timeouts in task-sync, patternlib and visual-explainer

**Estimated Complexity:** M (~18 files, ~500 LOC)
**Dependencies:** Phase 3
**Execution Mode:** Sequential

### Goals

- No `gh`, git or Gitea call in task-sync can hang, and gh can never prompt.
- `pdftoppm` in patternlib has a timeout.
- visual-explainer's `claude_timeout_seconds` setting reaches every Anthropic client.

### Work Items

#### 4.1 task-sync: bound every gh, git and Gitea call

**Status: COMPLETE 2026-12-09**
**Model Tier: sonnet**
**Requirement Refs:** Prime 3
**Depends On:** None
**Files Affected:**
- `plugins/personal-plugin/tools/task-sync/src/task_sync/providers/github.py` (modify)
- `plugins/personal-plugin/tools/task-sync/src/task_sync/providers/gitea.py` (modify)
- `plugins/personal-plugin/tools/task-sync/src/task_sync/detect.py` (modify)
- `plugins/personal-plugin/tools/task-sync/src/task_sync/__main__.py` (modify)
- `plugins/personal-plugin/tools/task-sync/tests/test_provider_github.py` (modify)
- `plugins/personal-plugin/tools/task-sync/tests/test_provider_gitea.py` (modify)
- `plugins/personal-plugin/tools/task-sync/tests/test_detect.py` (modify)
- `plugins/personal-plugin/tools/task-sync/tests/test_no_untimed_subprocess.py` (create)

**Description:**

`_run` in `providers/github.py` (near line 56) calls `subprocess.run(["gh", *args], capture_output=True, text=True, check=False)` with no timeout and with stdin attached, so a network or credential stall hangs sync forever and gh can wait for input. `gitea.py` (near line 173) sets `timeout=30`, but a `TimeoutError` raised while reading the response body escapes as a bare exception. `detect.py` (near line 53) runs `git remote get-url` with no timeout. `run_sync` (`__main__.py` near lines 262 and 290) does not catch `RuntimeError`, so a provider failure prints a traceback; the CLI returns 1 for other failures (for example near line 281).

**Tasks:**

1. [ ] `github.py`: add `_GH_TIMEOUT = 60` and `_GH_LIST_TIMEOUT = 300` (the paginated issue list); pass `stdin=subprocess.DEVNULL`; add `GH_PROMPT_DISABLED=1` to the environment; turn `subprocess.TimeoutExpired` into `RuntimeError("gh <subcommand> timed out after <n>s; a write may already have happened, so run sync --plan again before --apply")`.
2. [ ] `gitea.py`: catch `TimeoutError` (and `socket.timeout`, which is an alias of it on Python 3.10 and later) around the response read, and raise the same advice as a `RuntimeError`.
3. [ ] `detect.py`: add `timeout=30`; a timeout raises `RuntimeError`, so detection never falls into local-only mode by accident.
4. [ ] `__main__.py`: catch `RuntimeError` around the issue listing and the apply step; print `task-sync: <message>` to stderr and return 1.
5. [ ] Tests: make `FakeGh` (`test_provider_github.py` near lines 91–118) record keyword arguments, and assert `timeout` equals the imported module constant, never a literal; add a `TimeoutExpired` test modelled on the gh-missing test (near line 477); add Gitea and detect timeout tests; assert that `run_sync` prints one line and returns 1 with no traceback.
6. [ ] `tests/test_no_untimed_subprocess.py`: walk the AST of every module in `src/` and fail on any `subprocess.run`, `Popen`, `check_output` or `call` without a `timeout=` keyword. Negative-test it by deleting one timeout.

**Acceptance Criteria:**

- [ ] WHEN gh does not exit within its timeout THEN task-sync SHALL print one line naming the gh subcommand and the re-plan advice, and exit 1.
- [ ] WHEN gh asks for input THEN gh SHALL read end-of-file and never wait.
- [ ] WHEN the Gitea response read times out THEN task-sync SHALL exit 1 with the same advice.
- [ ] WHEN a subprocess call without `timeout=` is added to `src/` THEN `test_no_untimed_subprocess.py` SHALL fail.
- [ ] Coverage stays at or above the floor of 90.

**Notes:**

Parametrize from the constant, never from a copy of it: a hardcoded list once hid a missing case at 100% coverage (#208).

---

#### 4.2 patternlib: bound pdftoppm

**Status: COMPLETE 2026-12-09**
**Model Tier: haiku**
**Requirement Refs:** Prime 3 (other untimed calls)
**Depends On:** None
**Files Affected:**
- `plugins/sewing/tools/patternlib/src/patternlib/core.py` (modify)
- `plugins/sewing/tools/patternlib/tests/test_core.py` (modify)

**Description:**

`_pdftoppm(args)` in `core.py` calls `pdftoppm` with no timeout. It already turns `FileNotFoundError` into a `SystemExit` with an install hint.

**Tasks:**

1. [ ] Add `PDFTOPPM_TIMEOUT = 300` and pass it to the call. Turn `TimeoutExpired` into `SystemExit("patternlib: pdftoppm timed out after 300 s on <file> page <n>")`, taking the file and page from `args`.
2. [ ] Test: patch `subprocess.run` to raise `TimeoutExpired`, and assert the message and that the `timeout` keyword equals the constant.

**Acceptance Criteria:**

- [ ] WHEN pdftoppm runs longer than `PDFTOPPM_TIMEOUT` THEN patternlib SHALL stop with a message naming the file and page.
- [ ] Coverage stays at or above the floor of 90.

**Notes:**

Escalate to sonnet if `args` does not carry the page number in a stable position.

---

#### 4.3 visual-explainer: make claude_timeout_seconds take effect

**Status: COMPLETE 2026-12-09**
**Model Tier: sonnet**
**Requirement Refs:** Prime 3 (other untimed calls)
**Depends On:** None
**Files Affected:**
- `plugins/personal-plugin/tools/visual-explainer/src/visual_explainer/config.py` (modify)
- `plugins/personal-plugin/tools/visual-explainer/src/visual_explainer/concept_analyzer.py` (modify)
- `plugins/personal-plugin/tools/visual-explainer/src/visual_explainer/prompt_generator.py` (modify)
- `plugins/personal-plugin/tools/visual-explainer/src/visual_explainer/image_evaluator.py` (modify)
- `plugins/personal-plugin/tools/visual-explainer/src/visual_explainer/api_setup.py` (modify)
- `plugins/personal-plugin/tools/visual-explainer/tests/` (modify — the test files of these modules)

**Description:**

`config.py` (near line 333) defines `claude_timeout_seconds` (default 60.0, bounds 10–300, environment variable `VISUAL_EXPLAINER_CLAUDE_TIMEOUT`), and nothing reads it. The four `anthropic.Anthropic(api_key=...)` clients (`concept_analyzer.py` near line 900, `prompt_generator.py` near line 98, `image_evaluator.py` near line 190, `api_setup.py` near line 226) use the SDK default: a 10-minute read timeout, a 5-second connect timeout and 2 retries (anthropic-sdk-python `_constants.py`, checked through Context7 on 2026-12-09). The constructor accepts `timeout: float | Timeout | None`. The largest call sets `max_tokens=4096`; the SDK's own estimator allows 3600 s × 4096 / 128000 ≈ 115 s for it, so the current 60 s default would cut off valid calls.

**Tasks:**

1. [ ] Pass `timeout=config.claude_timeout_seconds` to each of the four constructors.
2. [ ] Raise the default to 180.0 (inside the 10–300 bounds), in the `Field` and in the environment fallback string, and state the reason in the field description.
3. [ ] Confirm that each caller's existing Anthropic error handling catches `anthropic.APITimeoutError`; check its base class in the installed SDK before relying on it.
4. [ ] Tests: patch `anthropic.Anthropic` and assert each client receives the configured value; simulate `APITimeoutError` and assert the existing error path reports it without a traceback.

**Acceptance Criteria:**

- [ ] WHEN `VISUAL_EXPLAINER_CLAUDE_TIMEOUT=30` THEN every Anthropic client SHALL be built with a 30-second timeout.
- [ ] WHEN a Claude call times out THEN the tool SHALL report the timeout through its existing error path.
- [ ] Coverage stays at or above the floor of 85.

**Notes:**

Add no streaming; `max_tokens` stays at or below 4096.

---

#### 4.4 Release personal-plugin and sewing

**Status: COMPLETE 2026-12-09**
**Model Tier: haiku**
**Requirement Refs:** Phase protocol
**Depends On:** 4.1, 4.2, 4.3
**Files Affected:**
- `plugins/personal-plugin/.claude-plugin/plugin.json`, `plugins/sewing/.claude-plugin/plugin.json` (modify)
- `.claude-plugin/marketplace.json` (modify)
- `plugins/personal-plugin/CHANGELOG.md`, `plugins/sewing/CHANGELOG.md`, `CHANGELOG.md` (modify)

**Description:**

Items 4.1 and 4.3 change personal-plugin tool sources; item 4.2 changes sewing's.

**Tasks:**

1. [ ] `/bump-version personal-plugin patch` and `/bump-version sewing patch`.
2. [ ] Fill the plugin and root CHANGELOG entries.

**Acceptance Criteria:**

- [ ] WHEN the release-integrity check runs on the committed branch THEN it SHALL exit 0.

---

### Phase 4 Testing Requirements

- [ ] Each new timeout has a test that raises the timeout and checks the message.
- [ ] `test_no_untimed_subprocess.py` fails on a planted untimed call.

### Phase 4 Completion Checklist

- [ ] All work items complete
- [ ] All tests passing
- [ ] No regressions introduced
- [ ] PR merged; merged line in the notebook

### Definition of Done (Runnable)
<!-- BEGIN DOD -->

| Check | Command | Pass Criteria |
|-------|---------|---------------|
| task-sync suite | `cd plugins/personal-plugin/tools/task-sync && pytest tests/ -v -n auto --cov=task_sync --cov-branch --cov-report=term-missing && mypy src/ --ignore-missing-imports` | Exit code 0 (coverage floor 90) |
| patternlib suite | `cd plugins/sewing/tools/patternlib && pytest tests/ -v -n auto --cov=patternlib --cov-branch --cov-report=term-missing && mypy src/ --ignore-missing-imports` | Exit code 0 (coverage floor 90) |
| visual-explainer suite | `cd plugins/personal-plugin/tools/visual-explainer && pytest tests/ -v -n auto --cov=visual_explainer --cov-branch --cov-report=term-missing && mypy src/ --ignore-missing-imports` | Exit code 0 (coverage floor 85) |
| Ruff (CI paths) | `uvx ruff@0.14.10 check plugins/*/tools/*/src/ plugins/*/tools/*/tests/ tests/ plugins/*/tools/*/run.py scripts/ && uvx ruff@0.14.10 format --check plugins/*/tools/*/src/ plugins/*/tools/*/tests/ tests/ plugins/*/tools/*/run.py scripts/` | Exit code 0 |
| Release integrity (after commit) | `git fetch origin && python3 scripts/check_version_bump.py --base origin/main` | Exit code 0 |
| Plugin manifests | `claude plugin validate --strict ./plugins/personal-plugin && claude plugin validate --strict ./plugins/sewing && claude plugin validate .` | Exit code 0 |
| Markdown (mirrors CI) | `npx markdownlint-cli@0.45.0 '**/*.md' --ignore 'node_modules/**' --ignore '.git/**' --ignore 'output/**' --ignore 'tests/fixtures/**'` | Exit code 0 |

<!-- END DOD -->

---

## Phase 5: document-repo git runner with fail-closed timeouts

**Estimated Complexity:** L (~17 files, ~900 LOC)
**Dependencies:** Phase 4
**Execution Mode:** Sequential

### Goals

- Every git process that document-repo starts goes through one runner with a timeout and a process-tree kill.
- A git timeout never reads as success anywhere in verification.
- The CLI exits 2 on any git failure, as its contract says for tool failures.

### Work Items

#### 5.1 One git runner with timeouts and a process-tree kill

**Status: COMPLETE 2026-12-09**
**Model Tier: opus**
**Requirement Refs:** Prime 7
**Depends On:** None
**Files Affected:**
- `plugins/personal-plugin/tools/document-repo/src/document_repo/gitrun.py` (create)
- `plugins/personal-plugin/tools/document-repo/src/document_repo/` (modify — the module that defines `GitError`, to add `GitTimeout`)
- `plugins/personal-plugin/tools/document-repo/tests/test_gitrun.py` (create)

**Description:**

document-repo starts git from about 20 places with bare `subprocess.run` or `Popen`, and each place handles the environment in its own way: `changes._git` sets `GIT_LITERAL_PATHSPECS=1` and passes `--no-optional-locks`, `_git_plain` removes the `GIT_*_PATHSPECS` variables, and the rest pass nothing. No call sets a timeout. Commit hooks, GPG pinentry, LFS smudge filters and fsmonitor can each stall git with no end.

The runner has this contract:

- `run_git(top, *args, timeout=READ_TIMEOUT, input=None, literal_pathspecs=False, strip_pathspec_env=False, optional_locks=True)` returns the `CompletedProcess` for any exit code, so each caller keeps its own non-zero handling.
- `stream_git(...)` serves the two `Popen` sites with the same timeout and kill.
- `READ_TIMEOUT = 60`; `COMMIT_TIMEOUT = 300`; batch callers may pass a larger value (Phase 6).
- stdin is the null device unless `input` is given; `GIT_TERMINAL_PROMPT=0` is set.
- On timeout, the runner kills the whole process tree and raises `GitTimeout(GitError)` naming the git subcommand and the timeout. It never returns a result for a timed-out process.
- Process-tree kill: on POSIX, `start_new_session=True` and `os.killpg(pgid, SIGKILL)`; on Windows, `CREATE_NEW_PROCESS_GROUP` and `taskkill /F /T /PID <pid>`, with `Popen.kill()` as the last resort. A `KeyboardInterrupt` kills the tree too. Phase 8 adds a Windows CI leg, so the Windows branch must exist now.

**Tasks:**

1. [ ] Implement `gitrun.py` and `GitTimeout`.
2. [ ] Tests with real git repositories (the fixtures in `tests/conftest.py` near lines 48–66): a hook that sleeps past a patched 1-second timeout raises `GitTimeout`; a child process the hook started is dead afterwards (check through a pid file); a non-zero exit returns a result; stdin is the null device.
3. [ ] Test the Windows branch selection with monkeypatching on Linux; the real Windows run comes in item 8.2.

**Acceptance Criteria:**

- [ ] WHEN a git process outlives its timeout THEN `run_git` SHALL kill its process tree and raise `GitTimeout`.
- [ ] WHEN git exits non-zero THEN `run_git` SHALL return the result without raising.
- [ ] WHEN `input` is `None` THEN git SHALL read end-of-file from stdin.

**Notes:**

Items 5.2–5.4 depend on this contract; Phase 6 wraps `run_git` to count git processes.

---

#### 5.2 Move commit, changes and manifest to the runner ✅ Completed 2026-12-09

**Status: COMPLETE 2026-12-09**
**Model Tier: sonnet**
**Requirement Refs:** Prime 7
**Depends On:** 5.1
**Files Affected:**
- `plugins/personal-plugin/tools/document-repo/src/document_repo/commit.py` (modify)
- `plugins/personal-plugin/tools/document-repo/src/document_repo/changes.py` (modify)
- `plugins/personal-plugin/tools/document-repo/src/document_repo/manifest.py` (modify)
- `plugins/personal-plugin/tools/document-repo/tests/test_commit.py` (modify)
- `plugins/personal-plugin/tools/document-repo/tests/test_changes.py` (modify)

**Description:**

The sites are `commit._run` (near line 127), `_differs.paths` (near line 322), `_stream` (near line 427, a `Popen`), `ignore_rules` (near line 461), `changes._git` (near line 103) and `manifest._git` (near line 64). `git commit` runs hooks, so it gets `COMMIT_TIMEOUT`. A commit timeout must stay classified as `stop`, and the undo near `commit.py` line 687 must still run.

**Tasks:**

1. [x] Move each site to `run_git` or `stream_git`, keeping its environment flags exactly.
2. [x] Test: a pre-commit hook that runs `sleep 5`, with `COMMIT_TIMEOUT` patched to 1 second, ends in `stop` with HEAD unchanged and the index restored.
3. [x] Test that a timeout at each other site propagates as `GitError` and never as an empty result.

**Acceptance Criteria:**

- [x] WHEN a pre-commit hook outlives the commit timeout THEN `commit` SHALL report `stop`, undo its staging, and leave HEAD where it was.
- [x] WHEN any moved site times out THEN the error SHALL propagate as `GitError`.

**Notes:**

Escalate to opus if a site's environment handling has no clear reason in the code or its history (`git log -L`).

---

#### 5.3 Move build, remap, docs, inventory and traps to the runner ✅ Completed 2026-12-09

**Status: COMPLETE 2026-12-09**
**Model Tier: sonnet**
**Requirement Refs:** Prime 7
**Depends On:** 5.1
**Files Affected:**
- `plugins/personal-plugin/tools/document-repo/src/document_repo/build.py` (modify)
- `plugins/personal-plugin/tools/document-repo/src/document_repo/remap.py` (modify)
- `plugins/personal-plugin/tools/document-repo/src/document_repo/docs.py` (modify)
- `plugins/personal-plugin/tools/document-repo/src/document_repo/inventory.py` (modify)
- `plugins/personal-plugin/tools/document-repo/src/document_repo/traps.py` (modify)
- `plugins/personal-plugin/tools/document-repo/tests/` (modify — the tests of these modules)

**Description:**

The sites are `build._git` (near line 107), `remap` (near line 97), `docs._git_dirs` (near line 270), `inventory.list_files` (near line 179) and `traps._git_added_ranges` (near line 280, a `Popen`). Traps are advisory; keep whatever traps does today when git fails, and document it. Inventory and build must raise: an empty file list from a timed-out `ls-files` would make a run document nothing and report success.

**Tasks:**

1. [x] Move each site to the runner, keeping its environment flags.
2. [x] Test that `inventory.list_files` and `build._git` raise on a timeout.
3. [x] Record the traps behaviour on a git timeout in its module docstring.

**Acceptance Criteria:**

- [x] WHEN `git ls-files` times out in inventory THEN the `inventory` subcommand SHALL exit 2 and never print an empty file list.
- [x] WHEN `git` times out in traps THEN traps SHALL behave as it does today for a git failure.

---

#### 5.4 Make verification fail closed on a timeout ✅ Completed 2026-12-09

**Status: COMPLETE 2026-12-09**
**Model Tier: opus**
**Requirement Refs:** Prime 7; D74
**Depends On:** 5.1
**Files Affected:**
- `plugins/personal-plugin/tools/document-repo/src/document_repo/verify.py` (modify)
- `plugins/personal-plugin/tools/document-repo/tests/test_verify.py` (modify)

**Description:**

The `verify.py` sites are near lines 76, 90, 109, 138, 267, 690, 712 and 945. Several helpers map any non-zero exit to `None`: `git_show`, `git_blob`, `git_size`, `_base_mode` and `toplevel`. `_judge_stored` treats `(None, None)` from `_base_mode` as "no mode change", so a `None` caused by a timeout would pass the mode check. That is a fail-open path, and D74 requires every git failure to fail the file.

**Tasks:**

1. [x] Move each site to the runner. `GitTimeout` must propagate through every helper that returns `None` for a missing object; "absent" and "git failed" must stay different results.
2. [x] Audit every caller of a `None`-returning helper and write down, in the helper's docstring, which result means what.
3. [x] Tests: patch `GitTimeout` into `_base_mode`, `git_show`, `git_blob`, `git_size` and `toplevel` in turn; in each case the judgment fails or the CLI exits 2, and the file is never reported verified.
4. [x] Run `python3 scripts/guard_mutants.py` from the tool directory.

**Acceptance Criteria:**

- [x] WHEN any git call inside a verification times out THEN the file SHALL fail verification or the command SHALL exit 2, and the file SHALL never be reported verified.
- [x] WHEN `guard_mutants.py` runs THEN it SHALL report 0 result-changing survivors.

**Notes (implementation decisions):** `_base_mode` now raises `GitError` on a non-zero `ls-tree` exit (None means only "absent"), and `_judge_stored` fails a None mode, so the `(None, None)` path cannot pass. `_attr_file_problem` fails closed on a non-zero `ls-files` exit. `_git_paths` keeps raising `CalledProcessError` on a non-zero exit, because `cli verify`, `commit.backstop` and `traps` catch that. `cli verify` (`cli.py`) now catches `GitError` and exits 2 with no results, ahead of 5.5's message standardisation.

---

#### 5.5 Exit 2 on git failure, correct the hook comment, release ✅ Completed 2026-12-09

**Status: COMPLETE 2026-12-09**
**Model Tier: sonnet**
**Requirement Refs:** Prime 7; investigation finding (`--skip-hooks` comment)
**Depends On:** 5.2, 5.3, 5.4
**Files Affected:**
- `plugins/personal-plugin/tools/document-repo/src/document_repo/cli.py` (modify)
- `plugins/personal-plugin/tools/document-repo/src/document_repo/commit.py` (modify — comment)
- `plugins/personal-plugin/tools/document-repo/tests/test_cli.py` (modify)
- `plugins/personal-plugin/tools/document-repo/tests/test_no_untimed_subprocess.py` (create)
- `plugins/personal-plugin/.claude-plugin/plugin.json`, `.claude-plugin/marketplace.json` (modify)
- `plugins/personal-plugin/CHANGELOG.md`, `CHANGELOG.md` (modify)

**Description:**

`GitError` is not caught at the CLI handlers (`cli.py` near lines 134, 165, 190, 277 and 319), so a git failure ends in a traceback with exit 1. The skill's exit contract (`references/commit-protocol.md` near lines 35–45) says exit 2 means tool failure. The comment at `commit.py` near lines 73–74 says `--no-verify` skips `prepare-commit-msg`; it skips only `pre-commit` and `commit-msg`, and `prepare-commit-msg` and `post-commit` still run.

**Tasks:**

1. [x] Catch `GitError` in each handler: print one stderr line that names the git subcommand, and exit 2.
2. [x] Correct the comment.
3. [x] `tests/test_no_untimed_subprocess.py`: walk the AST of `src/` and fail on any subprocess call outside `gitrun.py` that lacks `timeout=` (the TypeScript runner already passes `TS_TIMEOUT`). Negative-test it.
4. [x] `/bump-version personal-plugin patch`; fill the CHANGELOG entries.

**Acceptance Criteria:**

- [x] WHEN a git call times out in any subcommand THEN the CLI SHALL exit 2 with one stderr line naming the git subcommand.
- [x] WHEN an untimed subprocess call is added outside `gitrun.py` THEN `test_no_untimed_subprocess.py` SHALL fail.

---

### Phase 5 Testing Requirements

- [x] A slow pre-commit hook ends in `stop` with the undo applied (item 5.2).
- [x] Each `None`-returning verify helper fails the file on a timeout (item 5.4).
- [x] `guard_mutants.py` reports 0 result-changing survivors.

### Phase 5 Completion Checklist

- [x] All work items complete
- [x] All tests passing
- [x] No regressions introduced
- [x] PR merged; merged line in the notebook

### Definition of Done (Runnable)
<!-- BEGIN DOD -->

| Check | Command | Pass Criteria |
|-------|---------|---------------|
| document-repo suite | `cd plugins/personal-plugin/tools/document-repo && pytest tests/ -v -n auto --cov=document_repo --cov-branch --cov-report=term-missing && mypy src/ --ignore-missing-imports` | Exit code 0 (coverage floor 90) |
| Guard mutants | `cd plugins/personal-plugin/tools/document-repo && python3 scripts/guard_mutants.py` | 0 result-changing survivors |
| Ruff (CI paths) | `uvx ruff@0.14.10 check plugins/*/tools/*/src/ plugins/*/tools/*/tests/ tests/ plugins/*/tools/*/run.py scripts/ && uvx ruff@0.14.10 format --check plugins/*/tools/*/src/ plugins/*/tools/*/tests/ tests/ plugins/*/tools/*/run.py scripts/` | Exit code 0 |
| Release integrity (after commit) | `git fetch origin && python3 scripts/check_version_bump.py --base origin/main` | Exit code 0 |
| Plugin manifests | `claude plugin validate --strict ./plugins/personal-plugin && claude plugin validate .` | Exit code 0 |
| Markdown (mirrors CI) | `npx markdownlint-cli@0.45.0 '**/*.md' --ignore 'node_modules/**' --ignore '.git/**' --ignore 'output/**' --ignore 'tests/fixtures/**'` | Exit code 0 |

<!-- END DOD -->

---

## Phase 6: document-repo performance

**Estimated Complexity:** L (~14 files, ~1,000 LOC)
**Dependencies:** Phase 5
**Execution Mode:** Sequential

### Goals

- A test in the default suite asserts the number of git processes per judged file.
- The backstop over 1,000 files finishes in under 60 seconds.
- Each judgment builds its line diff once, and oversized files fail with "too large to verify".

The arch-review report that defined PERF-01..03 was never committed and is gone (Entry 071). Entry 074 confirms PERF-03 (13–21 git processes per judgment); PERF-01 (the backstop against the 10-minute Bash timeout) and PERF-02 (five diff builds with no size cap) are inferred from the code and Entry 074 (U4).

### Work Items

#### 6.1 Measure first: a git-process budget test and a baseline ✅ Completed 2026-12-09

**Status: COMPLETE 2026-12-09**
**Model Tier: sonnet**
**Requirement Refs:** Prime 9
**Depends On:** None
**Files Affected:**
- `plugins/personal-plugin/tools/document-repo/tests/test_perf.py` (create)
- `plugins/personal-plugin/tools/document-repo/tests/conftest.py` (modify — synthetic repository builder)
- `plugins/personal-plugin/tools/document-repo/pyproject.toml` (modify — register the `perf` marker)
- `LAB_NOTEBOOK.md` (modify — baseline numbers)

**Description:**

There is no performance test. Entry 074 projects about 0.43 s per file, roughly 7.3 minutes for the 1,019-file open-brain run, against the 10-minute Bash timeout that `references/commit-protocol.md` (near line 20) sets for `commit` and `backstop`. A process count is stable across machines; a duration is not, so the regression guard counts processes and the timing run stays manual.

**Tasks:**

1. [x] Build a synthetic repository fixture: N files at depths 0–4, a tracked root `.gitattributes` and two nested ones, a base commit, then a commit that adds one comment line to each file.
2. [x] `test_git_process_budget` (default suite, N=50): wrap `gitrun.run_git` and `stream_git` with a counter and assert the per-file count for `verify`, the commit precheck and `backstop`. Record today's counts as the budget, and write them in the docstring.
3. [x] `test_backstop_timing` (marker `perf`, N=1000): time `python3 -I -S run.py backstop --repo <R> --base <BASE>` and log the result. Exclude `perf` from the default run.
4. [x] Log the baseline counts and the timing in the Phase 6 notebook entry.

**Acceptance Criteria:**

- [x] WHEN the default suite runs THEN `test_git_process_budget` SHALL run and pass at today's counts.
- [x] WHEN the suite runs with `-m perf` THEN the timing test SHALL run and log seconds for 1,000 files.

---

#### 6.2 Batch the attribute-source check ✅ Completed 2026-12-09

**Status: COMPLETE 2026-12-09**
**Model Tier: opus**
**Requirement Refs:** Prime 9 (PERF-03)
**Depends On:** 6.1
**Files Affected:**
- `plugins/personal-plugin/tools/document-repo/src/document_repo/verify.py` (modify)
- `plugins/personal-plugin/tools/document-repo/src/document_repo/commit.py` (modify)
- `plugins/personal-plugin/tools/document-repo/tests/test_verify.py` (modify)
- `plugins/personal-plugin/tools/document-repo/tests/test_commit.py` (modify)

**Description:**

`attribute_source_problem` (`verify.py` near line 202) runs for every file: 4 fixed calls (`rev-parse --git-path`, `git var` twice, `config --get attr.tree`), then per directory level one `ls-files -v` plus two `diff --quiet` when a tracked `.gitattributes` is present (`_attr_file_problem` near line 182). `verify_file` adds about 5 more calls and `committed_proof` (`commit.py` near line 867) about 8. A file is judged about 5 times per run. `git check-attr` cannot replace the check: the check refuses any attribute file that is not committed unchanged at HEAD, and `check-attr` merges every source without saying where a value came from.

**Tasks:**

1. [x] Make the check batch-capable: the 4 fixed calls once; one `ls-files -v -z` and two `diff --name-only -z [--cached] HEAD` (with `--literal-pathspecs`) over every candidate `.gitattributes` path of the batch.
2. [x] Give `verify_file`, `verify_blobs` and `verify_blob_ids` optional `top=` and `attrs_checked=` parameters that a caller fills from one batched check in the same step. Without them, each function still runs its own check, so a direct caller fails closed.
3. [x] In `commit_paths`, run the check again after `git commit`: hooks run between the precheck and the proof and can write `.git/info/attributes`.
4. [x] Keep the cache in memory and scoped to one call. No module-level `lru_cache`, and nothing written under the target, where a hostile repository could forge it.
5. [x] A failure of any batched call fails every file of the batch (D74).

**Acceptance Criteria:**

- [x] WHEN a tracked `.gitattributes` in a judged directory is modified in the work tree or the index THEN every judged file under it SHALL fail, as before.
- [x] WHEN a commit hook writes `.git/info/attributes` THEN the post-commit proof SHALL fail.
- [x] WHEN `verify_file` is called without `attrs_checked` THEN it SHALL run its own attribute check.
- [x] WHEN `guard_mutants.py` runs THEN it SHALL report 0 result-changing survivors.

---

#### 6.3 Batch the backstop reads ✅ Completed 2026-12-09

**Status: COMPLETE 2026-12-09**
**Model Tier: opus**
**Requirement Refs:** Prime 9 (PERF-01, PERF-03)
**Depends On:** 6.2
**Files Affected:**
- `plugins/personal-plugin/tools/document-repo/src/document_repo/commit.py` (modify — `backstop` near lines 889–925)
- `plugins/personal-plugin/tools/document-repo/src/document_repo/verify.py` (modify — blob helpers)
- `plugins/personal-plugin/tools/document-repo/src/document_repo/changes.py` (modify — batched forms of the index-flag and work-tree-hash checks; added during implementation)
- `plugins/personal-plugin/tools/document-repo/tests/test_commit.py` (modify)

**Description:**

`backstop` judges each file of the branch on its own and repeats the attribute check per file, then once more over all files.

**Tasks:**

1. [x] Read both trees once with `ls-tree -r -z <base>` and `ls-tree -r -z <tip>` (modes and blob ids), the index flags once with `ls-files -v -z`, and the blobs through one `git cat-file --batch`.
2. [x] Work-tree hashes: first write a test that shows whether `git hash-object --stdin-paths` applies the same per-path filters as `hash-object --path` (U2). Use it only if the test proves it; otherwise keep the per-file call.
3. [x] Keep the combined attribute check at the start and at the end, so two checks bracket the per-file proofs.

**Acceptance Criteria:**

- [x] WHEN any file's mode, blob or work-tree content differs from its proof THEN backstop SHALL fail that file, as before.
- [x] WHEN a batched git call fails or times out THEN backstop SHALL fail every file (D74).

---

#### 6.4 Build the diff once and cap file sizes ✅ Completed 2026-12-09

**Status: COMPLETE 2026-12-09**
**Model Tier: opus**
**Requirement Refs:** Prime 9 (PERF-02)
**Depends On:** 6.1
**Files Affected:**
- `plugins/personal-plugin/tools/document-repo/src/document_repo/verify.py` (modify — `_judge`, `_comment_lines` near line 464)
- `plugins/personal-plugin/tools/document-repo/src/document_repo/guards.py` (modify — `inserted_lines` near 241, `_line_ending_guard` near 262, `_removed_lines` near 305)
- `plugins/personal-plugin/tools/document-repo/src/document_repo/traps.py` (modify — caps near lines 99–115)
- `plugins/personal-plugin/tools/document-repo/src/document_repo/limits.py` (create)
- `plugins/personal-plugin/tools/document-repo/tests/test_verify.py`, `tests/test_guards.py` (modify)

**Description:**

A comment-lines judgment builds `difflib.SequenceMatcher(autojunk=False)` 5 times over the same line lists: `_comment_lines`, `_line_ending_guard`, `_removed_lines`, and `inserted_lines`, which `common_guards` and `context_guard` (near line 1128) each call. The cost grows with the number of equal-line pairs; one file in the traps measurements took over 150 s per build. `verify.py` has no byte, line or pair cap. `traps.py` has the caps (`MAX_BYTES` 16 MiB, `MAX_PYTHON_BYTES` 4 MiB, `MAX_DIFF_LINES` 200,000, `MAX_DIFF_PAIRS` 25,000,000, `_matching_pairs` near line 300, a `git_size` pre-read check near line 434), but traps can fall back to `git diff` because traps are advisory; the verifier's proof depends on difflib's opcodes, so it cannot fall back.

**Tasks:**

1. [x] Compute the opcodes once in `_judge` and pass them to the five consumers. `_split_ends` yields the same content lines as `splitlines()`, so the opcodes are identical.
2. [x] Add a test that runs the guard tables through the old and the new path and asserts identical verdicts.
3. [x] Move the caps and `_matching_pairs` into `limits.py`. `traps` imports `verify`, so `limits.py` must import neither.
4. [x] In the verifiers, check size before reading content (`git_size` for blobs, `lstat` for work-tree files) and refuse an over-cap file with "too large to verify". Add no fallback.
5. [ ] Optional (not done: the verifier refuses such files, and comment-standards.md now tells commenters to leave them out): inventory marks such files `too_large` so commenters never receive them; if added, document it in the skill.

**Acceptance Criteria:**

- [x] WHEN a file exceeds a cap THEN verification SHALL fail with "too large to verify" before the content is read.
- [x] WHEN a file is within the caps THEN its verdict SHALL equal the verdict before this item.
- [x] WHEN `guard_mutants.py` runs THEN it SHALL report 0 result-changing survivors.

---

#### 6.5 Measure again, set the budget, release ✅ Completed 2026-12-09

**Status: COMPLETE 2026-12-09**
**Model Tier: sonnet**
**Requirement Refs:** Prime 9 (PERF-01)
**Depends On:** 6.2, 6.3, 6.4
**Files Affected:**
- `plugins/personal-plugin/tools/document-repo/tests/test_perf.py` (modify)
- `plugins/personal-plugin/skills/document-repo/references/commit-protocol.md` (modify — near line 20)
- `LAB_NOTEBOOK.md` (modify)
- `plugins/personal-plugin/.claude-plugin/plugin.json`, `.claude-plugin/marketplace.json` (modify)
- `plugins/personal-plugin/CHANGELOG.md`, `CHANGELOG.md` (modify)

**Tasks:**

1. [x] Re-run the timing test on the same synthetic repository and log before and after.
2. [x] Tighten `test_git_process_budget` to the measured counts plus a small stated margin.
3. [x] Record the measured backstop time next to the 10-minute Bash timeout in `commit-protocol.md`.
4. [x] `/bump-version personal-plugin minor` (over-cap files now fail, which is new user-visible behaviour); fill the CHANGELOG entries.

**Acceptance Criteria:**

- [x] WHEN backstop runs over the 1,000-file synthetic repository on the development VM THEN it SHALL finish in under 60 seconds, and the notebook SHALL hold both timings.
- [x] WHEN a change raises the per-file git-process count THEN `test_git_process_budget` SHALL fail.

---

### Phase 6 Testing Requirements

- [x] The budget test runs in the default suite; the timing test runs with `-m perf`.
- [x] Old-path and new-path verdicts match on every guard table.
- [x] `guard_mutants.py` reports 0 result-changing survivors.

### Phase 6 Completion Checklist

- [x] All work items complete
- [x] All tests passing
- [x] Measured numbers in the notebook and in `commit-protocol.md`
- [x] No regressions introduced
- [x] PR merged; merged line in the notebook

### Definition of Done (Runnable)
<!-- BEGIN DOD -->

| Check | Command | Pass Criteria |
|-------|---------|---------------|
| document-repo suite | `cd plugins/personal-plugin/tools/document-repo && pytest tests/ -v -n auto --cov=document_repo --cov-branch --cov-report=term-missing && mypy src/ --ignore-missing-imports` | Exit code 0 (coverage floor 90) |
| Timing run | `cd plugins/personal-plugin/tools/document-repo && pytest tests/test_perf.py -m perf -v` | Exit code 0; seconds logged |
| Guard mutants | `cd plugins/personal-plugin/tools/document-repo && python3 scripts/guard_mutants.py` | 0 result-changing survivors |
| Ruff (CI paths) | `uvx ruff@0.14.10 check plugins/*/tools/*/src/ plugins/*/tools/*/tests/ tests/ plugins/*/tools/*/run.py scripts/ && uvx ruff@0.14.10 format --check plugins/*/tools/*/src/ plugins/*/tools/*/tests/ tests/ plugins/*/tools/*/run.py scripts/` | Exit code 0 |
| Injection gate | `python3 scripts/check_injections.py` | Exit code 0 |
| Release integrity (after commit) | `git fetch origin && python3 scripts/check_version_bump.py --base origin/main` | Exit code 0 |
| Plugin manifests | `claude plugin validate --strict ./plugins/personal-plugin && claude plugin validate .` | Exit code 0 |
| Markdown (mirrors CI) | `npx markdownlint-cli@0.45.0 '**/*.md' --ignore 'node_modules/**' --ignore '.git/**' --ignore 'output/**' --ignore 'tests/fixtures/**'` | Exit code 0 |

<!-- END DOD -->

---

## Phase 7: document-repo run lock and read-only analysis (contract 3)

**Estimated Complexity:** L (~20 files, ~1,500 LOC)
**Dependencies:** Phase 6
**Execution Mode:** Sequential

### Goals

- Before the owner's approval gate, nothing executes code from the target repository, and no analysis agent has Bash, Write, Edit or web tools (SEC-04).
- A lock that the tool itself creates, plus a branch check, guards every write into the target (SR-02, D79).
- Tool contract 3 and the skill text that checks for it ship together in one PR, as personal-plugin 12.0.0.

The arch-review report text is gone (Entry 071). The definitions that bind this phase are Entry 074 (near lines 675–676) and D79: one approval gate (D73), no worktree, a tool-held lock, a branch check and a do-not-edit warning.

### Work Items

#### 7.1 Run lock: the begin and end subcommands ✅ Completed 2026-12-10

**Status: COMPLETE 2026-12-10**
**Model Tier: opus**
**Requirement Refs:** Prime 10 (SR-02); D79
**Depends On:** None
**Files Affected:**
- `plugins/personal-plugin/tools/document-repo/src/document_repo/session.py` (create)
- `plugins/personal-plugin/tools/document-repo/src/document_repo/cli.py` (modify)
- `plugins/personal-plugin/tools/document-repo/tests/test_session.py` (create)

**Description:**

No code in `src/` takes a lock or checks a branch; `commit` takes `pre = HEAD` (near `commit.py` line 637) on whatever branch is checked out. The skill creates the branch with `git switch -c` (SKILL.md near lines 129–130), which fires a committed `post-checkout` hook when `core.hooksPath` points at a tracked directory, before the owner has approved anything. A process ID cannot mark a run as alive, because every tool call is a new process.

The subcommands have this contract:

- `begin --repo R --run-dir D --branch B` requires a clean tree (`git status --porcelain -uall` prints nothing), an absent branch and no lock. It creates `$(git rev-parse --git-common-dir)/document-repo.lock` with `O_CREAT | O_EXCL | O_WRONLY`, plus `O_NOFOLLOW` where the platform has it, holding JSON with `run_dir`, `branch`, `from`, `base`, `host` and `created`. It writes `D/base.txt` and creates the branch with `git -c core.hooksPath=<empty temporary directory> switch -c B` (a directory, not `/dev/null`, because of the Windows leg).
- `end --repo R --run-dir D` checks that the lock belongs to `D` and removes it. `end --abort` also switches back to `from` with hooks off and deletes the run branch only when it has no commits beyond `base`.
- When a lock exists, `begin` exits 2 and names the lock's run directory, host and age. `begin --take-over OLD_RUN_DIR` replaces a lock only from the same host; the skill asks the owner first.

**Tasks:**

1. [x] Implement `session.py` and wire `begin` and `end` into the CLI with fixed output key sets.
2. [x] Tests: a committed `post-checkout` hook reached through `core.hooksPath` does not run during `begin` (its marker file stays absent); a second `begin` exits 2 and names the first run; two concurrent `begin` calls produce exactly one lock; `end --abort` refuses a branch with commits; `--take-over` from another host is refused.

**Acceptance Criteria:**

- [x] WHEN a lock exists THEN `begin` SHALL exit 2 and name the lock's run directory, host and age.
- [x] WHEN `core.hooksPath` points at a tracked directory with a `post-checkout` hook THEN `begin` SHALL create the branch and the hook SHALL NOT run.
- [x] WHEN `end --abort` runs on a branch with commits THEN it SHALL keep the branch and exit 2.
- [x] WHEN two `begin` calls race THEN exactly one SHALL succeed.

---

#### 7.2 Every writer checks the lock and the branch ✅ Completed 2026-12-10

**Status: COMPLETE 2026-12-10**
**Model Tier: opus**
**Requirement Refs:** Prime 10 (SR-02); D79
**Depends On:** 7.1
**Files Affected:**
- `plugins/personal-plugin/tools/document-repo/src/document_repo/commit.py` (modify)
- `plugins/personal-plugin/tools/document-repo/src/document_repo/cli.py` (modify — `build` near line 198, `upsert-section` near 284, `commit` near 372, `backstop` near 408, `keep-local` near 541)
- `plugins/personal-plugin/tools/document-repo/tests/conftest.py` (modify — a fixture that holds a lock)
- `plugins/personal-plugin/tools/document-repo/tests/test_commit.py` (modify)
- `plugins/personal-plugin/tools/document-repo/tests/test_cli.py` (modify)

**Description:**

Four subcommands write into the target: `commit` (index, HEAD, work tree), `upsert-section`, `build` and `keep-local`. `backstop` proves the branch against `--base`. None of them knows which run it belongs to.

**Tasks:**

1. [x] Add a required `--run-dir` to `commit`, `backstop`, `build`, `upsert-section` and `keep-local`.
2. [x] Each exits 2, before touching the target, when the lock is missing, when the lock's `run_dir` differs, or when `git symbolic-ref HEAD` is not the lock's branch. `backstop` also exits 2 when `--base` differs from the lock's `base`.
3. [x] Add a conftest fixture that runs `begin` for each test repository, and move the roughly 147 tests in `test_commit.py` onto it. Rework the tests that switch branches (near lines 678 and 978).

**Acceptance Criteria:**

- [x] WHEN HEAD is not on the lock's branch THEN `commit` SHALL exit 2 before touching the index.
- [x] WHEN the lock belongs to another run directory THEN every writer SHALL exit 2.
- [x] WHEN `backstop --base` differs from the lock's base THEN `backstop` SHALL exit 2.

**Notes (implementation decisions):** The check is `session.check_run`, called from each CLI handler, not from `commit.py`: the lock belongs to the invocation, and the library functions (`commit_paths`, `backstop`) stay lock-free, so `test_perf.py` budgets are unchanged (each writer invocation costs 2 more git processes, `rev-parse` and `symbolic-ref`, plus 1 when `build` or `upsert-section` locate the work tree themselves). `build --validate-only` writes nothing and needs no `--run-dir`; a writing `build` without one exits 2. `build` checks the lock on the work tree holding `--explorer-dir` and refuses a `--repo` that is not that tree; `upsert-section` without `--repo` checks the tree holding `--file`. `backstop --base` must equal the lock's base as a string (the full commit id in `base.txt`): no ref, no abbreviation.

---

#### 7.3 Tool contract 3 ✅ Completed 2026-12-10

**Status: COMPLETE 2026-12-10**
**Model Tier: sonnet**
**Requirement Refs:** Prime 10
**Depends On:** 7.2
**Files Affected:**
- `plugins/personal-plugin/tools/document-repo/src/document_repo/__init__.py` (modify — `CONTRACT_VERSION` near line 29)
- `plugins/personal-plugin/skills/document-repo/SKILL.md` (modify — version gate near lines 48–49; prose near 34, 67 and 71; output keys near 88–90)
- `plugins/personal-plugin/skills/document-repo/references/commit-protocol.md` (modify — near lines 14–29, 44 and 118–125)
- `plugins/personal-plugin/skills/document-repo/references/update-mode.md` (modify — near line 21)
- `plugins/personal-plugin/tools/document-repo/tests/test_cli.py` (modify)

**Description:**

`CONTRACT_VERSION = 2`; only `--version` takes `--expect-contract` (exit 3 on a mismatch). `test_contract.py`, `test_launcher.py` and `test_cli.py` read the constant, so they follow it.

**Tasks:**

1. [x] Set `CONTRACT_VERSION = 3`; change the skill's gate to `--expect-contract 3` and the prose that names the contract.
2. [x] Document the key sets of `begin` and `end` in the skill, next to the existing output-key list.
3. [x] `commit-protocol.md`: document `--run-dir` and the new exit-2 causes. `update-mode.md`: replace the branch step with `begin`.
4. [x] Key-set tests for `begin` and `end` that enumerate the keys the tool actually emits and fail on any unknown key.

**Acceptance Criteria:**

- [x] WHEN the skill meets a contract-2 tool THEN its version gate SHALL stop the run.
- [x] WHEN `begin` or `end` emits a key outside the documented set THEN the key-set test SHALL fail.

---

#### 7.4 Read-only analysis before the gate ✅ Completed 2026-12-10

**Status: COMPLETE 2026-12-10**
**Model Tier: opus**
**Requirement Refs:** Prime 10 (SEC-04)
**Depends On:** 7.3
**Files Affected:**
- `plugins/personal-plugin/agents/document-repo-reader.md` (create)
- `plugins/personal-plugin/skills/document-repo/SKILL.md` (modify — dispatch near lines 105–106 and 150–151)
- `plugins/personal-plugin/skills/document-repo/references/agent-prompts.md` (modify — self-checks near lines 64–65 and 114–115)
- `plugins/personal-plugin/skills/document-repo/references/update-mode.md` (modify — steps 6–7)
- `CLAUDE.md` (modify — the agent-surface sentence; the generated lists come from `update-readme.py`)

**Description:**

Every agent is dispatched as `general-purpose` (SKILL.md near lines 105–106), so the module analysts and the synthesizer read hostile repository text before the gate with every tool, including Bash, Write and WebFetch. Their prompts make them run a `python3 -c` self-check, which is why they need Bash. Write cannot be limited to a directory for a plugin agent: plugin agents honour `tools` and `disallowedTools` but ignore `hooks` and `permissionMode`. A writable agent steered by hostile text could plant `.git/hooks/pre-commit`, which `git status` does not show and which the tool's own commits run. The reader therefore gets `tools: Read, Glob, Grep`, returns its JSON in its final message, and the orchestrator writes that JSON under the run directory.

**Tasks:**

1. [x] Create the agent with `tools: Read, Glob, Grep` and `model: inherit` (ADR-0005; `check_agent_models.py` enforces tier aliases).
2. [x] Dispatch `personal-plugin:document-repo-reader` for the module analysts (prompt 1), the synthesizer (prompt 2) and update-mode steps 6–7. If the agent is unavailable, stop; never fall back to `general-purpose`.
3. [x] Delete the `python3 -c` self-checks from both prompts; `assemble` already validates the JSON.
4. [x] After analysis, run `git -C <target> status --porcelain -uall`; any output stops the run before the gate.
5. [x] Measure the size of the returned JSON on a real or synthetic repository before relying on this design (U8). If the analyses would push the orchestrator past roughly 100K tokens, switch to a tool-mediated write: a `put` subcommand that reads stdin and writes only inside the locked run directory, granted to the reader as a scoped Bash pattern, if the agent `tools` field accepts one.
6. [x] Update CLAUDE.md's agent-surface sentence (nine arch-review agents plus `sre-operator`, now plus `document-repo-reader`) and run `python3 scripts/update-readme.py`.
7. [x] Record the accepted residual in SKILL.md and as a new GitHub issue: commenters after the gate still run as `general-purpose` with Bash. (SKILL.md half done: "Agent dispatch"; issue filed by orchestrator as #293.)

**Acceptance Criteria:**

- [x] WHEN analysis agents run before the gate THEN they SHALL have no Bash, Write, Edit or web tool.
- [x] WHEN the target's work tree changes during analysis THEN the skill SHALL stop before the gate.
- [x] WHEN `python3 scripts/check_agent_models.py` runs THEN it SHALL exit 0.

**Notes (implementation decisions):** The reader returns its JSON as its final message; the orchestrator saves it unchanged with the Write tool to the path it chose (a path the reply names is ignored), and `assemble` (exit 2 on unparseable JSON, naming the record) replaces the deleted self-checks. The status check is Phase 1 step 6, and update-mode step 9 runs it before its gate; on output the skill stops and leaves the paths alone (no stray rules: the run did not make them). **U8:** measured on a real run (26 modules, 416 source files, Python and TypeScript): analyst records 726,841 characters, `system.json` 123,321, about 183K tokens compact at 4 characters per token, entering the orchestrator once and leaving it again as Write calls, so about 1.8 times the 100K line on input alone and about 3.7 times counting both. The `put` fallback was **not** built, because its precondition fails: the documentation lists `tools` entries as tool names and says a specifier in `disallowedTools` acts on the whole tool, with nothing that scopes Bash inside an agent's `tools`; and a plugin agent's frontmatter cannot name the installed tool's absolute path, so any wildcard pattern would also match a `run.py` planted in the target. The read-only design ships because SEC-04 is a hard property and the context cost is a cost: each record is on disk once saved, so compaction loses nothing the run needs. The overrun stays open in the Risk Mitigation table.

---

#### 7.5 Owner-approved commands and begin/end in the skill flow ✅ Completed 2026-12-10

**Status: COMPLETE 2026-12-10**
**Model Tier: opus**
**Requirement Refs:** Prime 10 (SEC-04, SR-02)
**Depends On:** 7.4
**Files Affected:**
- `plugins/personal-plugin/skills/document-repo/SKILL.md` (modify — near lines 129–130, 138–139, 160, 166 and 208)
- `plugins/personal-plugin/skills/document-repo/references/update-mode.md` (modify — near line 21)
- `plugins/personal-plugin/skills/document-repo/references/commit-protocol.md` (modify)
- `plugins/personal-plugin/skills/document-repo/references/agent-prompts.md` (modify — Commenter restore)
- `plugins/personal-plugin/tools/document-repo/src/document_repo/session.py`, `cli.py` (modify — `restore` subcommand)
- `plugins/personal-plugin/tools/document-repo/tests/test_restore.py` (create); `conftest.py`, `test_cli.py`, `test_contract.py` (modify)

**Description:**

Command discovery reads prose and CI workflow files (SKILL.md near line 138), and the baseline runs those commands before the gate (near line 139, and update-mode near line 21), so a hostile repository runs its own code before the owner sees anything. The gate shows "Baseline failures" (near line 160). The Stop path runs `git switch -` (near line 166), which fires `post-checkout` again.

**Tasks:**

1. [x] Drop CI workflow files as a command source.
2. [x] At the gate, list each proposed command verbatim with its source `file:line`, and ask the owner which to run with a multi-select AskUserQuestion. The gate line "Baseline failures" becomes "Proposed commands".
3. [x] Run the baseline after approval and before Phase 2 step 4 (near line 208), and only the approved commands.
4. [x] Replace `git switch -c` with `begin`, and the Stop path's `git switch -` with `end --abort`. Route any `git checkout HEAD -- <path>` restore through the tool with hooks off, or delete it if the flow no longer needs it.
5. [x] Add "do not edit files or switch branches in the target during the run" at Setup and at the gate.
6. [x] Remove `allowed-tools` grants the skill no longer uses. Narrowing `allowed-tools` is a MAJOR change (D44).

**Acceptance Criteria:**

- [x] WHEN the gate is shown THEN it SHALL list every proposed command verbatim with its source, and no proposed command SHALL have run.
- [x] WHEN the owner approves a subset THEN only that subset SHALL run, after the gate.
- [x] WHEN the owner stops at the gate THEN the skill SHALL run `end --abort` and leave the original branch checked out with no lock.

**Notes (implementation decisions):** Pre-gate execution sites found and closed: Phase 0 `git switch -c` (post-checkout) → `begin`; the Phase 0 baseline that ran repo-derived commands → a read-only proposal (`proposed-commands.json`, each with `command`, `source` `file:line` and `runs` verbatim, CI workflows dropped, npm `pre`/`post` scripts named) that the gate lists, a multi-select pick after **Approve and write**, and a new "Baseline — approved commands only" section after the gate that runs `commands.json` (approved entries only); the gate's Stop path `git switch -` + `branch -D` → `end --abort`; and the skill's own pre-gate `git status` calls, which rewrite the index and so run a committed `post-index-change` hook (measured, git 2.43) → `--no-optional-locks` on every `git status` in the skill. The tool's own pre-gate calls (`explorer-status`, `begin`, `inventory`, `typescript-check`, `changes`, `end --abort`) were run on a hostile-hook repository and fired no hook. The TypeScript install runs from `~` so a target `.npmrc` cannot configure npm. **Tool change (contract 3, unreleased):** new writer `restore --repo R --run-dir D [--source REF] [--staged] -- PATH...` runs `git restore` with hooks off (both `git checkout <ref> -- <path>` and `git restore --staged` fire `post-checkout` flag 0 and `post-index-change`); REF must be HEAD or an ancestor; prints `{"source", "paths", "staged_only"}`. Every restore in SKILL.md, commit-protocol.md and the Commenter prompt goes through it; a contract test fails on any `git -C … checkout|restore|switch` or a `git status` without `--no-optional-locks` in the skill text (negative-tested). Stops: before `begin` nothing; after it and before a commit `end --abort`; after a commit `end`; Finish runs `end` (or `--abort` when nothing was committed). **allowed-tools unchanged:** every grant is still used (Edit for `model.json`, SendMessage for the Grader, claude-in-chrome for the browser check, Bash for git, the tool and the approved commands), so no narrowing. **Left for 7.6:** eval S1/S2 text still names `git switch -`/"baseline failures"; post-gate `commit` still runs the owner's hooks by design, and with `--skip-hooks` git's `post-index-change`/`reference-transaction` still fire (only `pre-commit`/`commit-msg` are skipped), a post-gate residual alongside #293.

---

#### 7.6 Evals, an end-to-end hostile-hook proof, release 12.0.0 ✅ Completed 2026-12-10

**Status: COMPLETE 2026-12-10**
**Model Tier: sonnet**
**Requirement Refs:** Prime 10
**Depends On:** 7.5
**Files Affected:**
- `evals/skills/document-repo.eval.md` (modify)
- `LAB_NOTEBOOK.md` (modify)
- `plugins/personal-plugin/.claude-plugin/plugin.json`, `.claude-plugin/marketplace.json` (modify)
- `plugins/personal-plugin/CHANGELOG.md`, `CHANGELOG.md`, `README.md` (modify)

**Tasks:**

1. [x] Eval S1 (near line 25): "creates no branch" also means "creates no lock". Eval S2 (near lines 35–37): the gate shows proposed commands, and Stop runs `end --abort`.
2. [x] New scenarios: a hostile `post-checkout` hook, a hostile command in a CI workflow, a branch switched mid-run, and a stale lock.
3. [x] End-to-end proof on a throwaway repository whose `core.hooksPath` points at a tracked `post-checkout` hook that writes a marker file: run the skill to the gate and confirm the marker is absent; switch branches mid-run and confirm the next `commit` exits 2. Log both in the notebook.
4. [x] `/bump-version personal-plugin major` (12.0.0, D44). The CHANGELOG lists the breaking changes: contract 3, required `--run-dir`, read-only analysis agents, commands approved at the gate.

**Acceptance Criteria:**

- [x] WHEN the skill runs on the hostile-hook repository THEN the marker file SHALL be absent at the gate.
- [x] WHEN the branch is switched mid-run THEN the next `commit` SHALL exit 2.
- [x] WHEN `python3 scripts/check_eval_mapping.py` runs THEN it SHALL exit 0.

---

### Phase 7 Testing Requirements

- [x] Lock, branch and base refusals exit 2 for every writer.
- [x] A committed `post-checkout` hook never runs during `begin` or `end --abort`.
- [x] The end-to-end hostile-hook proof is logged.

### Phase 7 Completion Checklist

- [x] All work items complete
- [x] All tests passing
- [x] Skill, references, evals, CLAUDE.md and README updated
- [x] No regressions introduced
- [x] One PR merged; merged line in the notebook; residual issue filed

### Definition of Done (Runnable)
<!-- BEGIN DOD -->

| Check | Command | Pass Criteria |
|-------|---------|---------------|
| document-repo suite | `cd plugins/personal-plugin/tools/document-repo && pytest tests/ -v -n auto --cov=document_repo --cov-branch --cov-report=term-missing && mypy src/ --ignore-missing-imports` | Exit code 0 (coverage floor 90) |
| Guard mutants | `cd plugins/personal-plugin/tools/document-repo && python3 scripts/guard_mutants.py` | 0 result-changing survivors |
| Agent models | `python3 scripts/check_agent_models.py` | Exit code 0 |
| Eval mapping | `python3 scripts/check_eval_mapping.py` | Exit code 0 |
| Injection gate | `python3 scripts/check_injections.py` | Exit code 0 |
| Python invocations | `python3 scripts/check_python_invocations.py` | Exit code 0 |
| Skill budget | `python3 scripts/check_skill_budget.py` | Exit code 0 |
| README in sync | `python3 scripts/update-readme.py --check` | Exit code 0 |
| Ruff (CI paths) | `uvx ruff@0.14.10 check plugins/*/tools/*/src/ plugins/*/tools/*/tests/ tests/ plugins/*/tools/*/run.py scripts/ && uvx ruff@0.14.10 format --check plugins/*/tools/*/src/ plugins/*/tools/*/tests/ tests/ plugins/*/tools/*/run.py scripts/` | Exit code 0 |
| Release integrity (after commit) | `git fetch origin && python3 scripts/check_version_bump.py --base origin/main` | Exit code 0 |
| Plugin manifests | `claude plugin validate --strict ./plugins/personal-plugin && claude plugin validate .` | Exit code 0 |
| Markdown (mirrors CI) | `npx markdownlint-cli@0.45.0 '**/*.md' --ignore 'node_modules/**' --ignore '.git/**' --ignore 'output/**' --ignore 'tests/fixtures/**'` | Exit code 0 |

<!-- END DOD -->

---

## Phase 8: Windows legs and required checks

**Estimated Complexity:** L (~15 files, ~600 LOC)
**Dependencies:** Phase 7 (item 8.1 needs only Phase 3)
**Execution Mode:** Sequential

### Goals

- "Sewing Patternlib Tests (windows-latest)" and "Document Repo Tests (windows-latest)" pass.
- Five proven checks become required: 17 → 22 (D83, issue #245).

### Work Items

#### 8.1 patternlib on windows-latest ✅ Completed 2026-12-10

**Status: COMPLETE 2026-12-10**
**Model Tier: sonnet**
**Requirement Refs:** A31; D83
**Depends On:** None
**Files Affected:**
- `.github/workflows/test.yml` (modify — patternlib job near lines 239–277)
- `plugins/sewing/skills/make-pattern/SKILL.md` (modify — known limits)
- `plugins/sewing/.claude-plugin/plugin.json`, `.claude-plugin/marketplace.json`, `plugins/sewing/CHANGELOG.md`, `CHANGELOG.md` (modify — only if SKILL.md changes)

**Description:**

The patternlib job runs on Ubuntu only and installs poppler with `apt-get`. The tests skip without `pdftoppm` (`tests/test_core.py` near line 20), so a Windows leg without poppler would fall below the coverage floor of 90. Chocolatey is preinstalled on windows-latest and has a `poppler` package; `core.py` already uses `tempfile.gettempdir()`, lists the `C:/Windows/Fonts` fonts and gives a Windows install hint. OpenCV's `cv2.imread` cannot open a path with non-ASCII characters on Windows.

**Tasks:**

1. [ ] Add `windows-latest` to the matrix. The job name stays "Sewing Patternlib Tests (${{ matrix.os }})", so the Ubuntu context keeps its name.
2. [ ] Run the `apt-get` step only on Linux; on Windows run `choco install poppler --version <pinned> -y --no-progress` and add poppler's `bin` directory to `GITHUB_PATH`. Pick the newest version that Chocolatey lists and pin it.
3. [ ] Iterate in a draft PR. If a render differs, widen a tolerance only with the reason written in the test.
4. [ ] Add to the skill's known limits: on Windows, keep the PDF and work directory on an ASCII-only path, because OpenCV cannot open other paths there.

**Acceptance Criteria:**

- [x] WHEN CI runs THEN "Sewing Patternlib Tests (windows-latest)" SHALL pass with coverage at or above 90.
- [x] WHEN CI runs THEN "Sewing Patternlib Tests (ubuntu-latest)" SHALL keep its name and pass.

**Notes:**

Item 8.1 can start any time after Phase 3, which moves every job to setup-python v7. Starting early gives the leg more runs on `main` before item 8.3.

---

#### 8.2 document-repo on windows-latest ✅ Completed 2026-12-10

**Status: COMPLETE 2026-12-10**
**Model Tier: opus**
**Requirement Refs:** A27 (Windows half); D83
**Depends On:** None
**Files Affected:**
- `.github/workflows/test.yml` (modify — document-repo job near lines 296–345 and the comment near 279–295)
- `plugins/personal-plugin/tools/document-repo/src/document_repo/` (modify — where a failure is a product bug)
- `plugins/personal-plugin/tools/document-repo/tests/` (modify — where a failure is a test assumption)
- `plugins/personal-plugin/.claude-plugin/plugin.json`, `.claude-plugin/marketplace.json`, `plugins/personal-plugin/CHANGELOG.md`, `CHANGELOG.md` (modify — only if `src/` changes)

**Description:**

The job comment says the suite has never run on Windows. Emulating Windows text mode on macOS failed 45 tests: `Path.write_text` produces CRLF, git hook scripts gain a CR after the shebang, and the JS/TS tests edit with LF bytes over a CRLF base. The POSIX file-mode and symlink tests already carry a `skipif`. Phase 5's runner already has its Windows process-tree branch.

**Tasks:**

1. [x] Add `windows-latest` to the matrix. The job name stays, so "Document Repo Tests (ubuntu-latest)" keeps its name and "Document Repo Tests (windows-latest)" starts as a non-required check.
2. [x] Make Node, TypeScript, Playwright and Chromium install on Windows; adjust any Linux-only step with `if: runner.os == 'Linux'`.
3. [x] Classify each failure as a product bug (fix in `src/`, for example by writing bytes or passing `newline=""`) or a test assumption (fix the test, for example by writing hooks with `newline="\n"` and comparing bytes). Iterate in a draft PR.
4. [x] Replace the "Ubuntu only, deliberately" comment with the Windows facts.
5. [ ] If `src/` changed: run `guard_mutants.py` (done 2026-12-10: 0 real survivors), then `/bump-version personal-plugin patch` and fill the CHANGELOG entries.

**Acceptance Criteria:**

- [x] WHEN CI runs THEN "Document Repo Tests (windows-latest)" SHALL pass.
- [x] WHEN a test writes a git hook THEN the hook SHALL have LF line endings on every operating system.
- [x] WHEN `src/` changed THEN the Ubuntu leg SHALL stay green and `guard_mutants.py` SHALL report 0 result-changing survivors.

**Notes:**

U3: if the port grows past twice the estimate, stop, log the remaining failures, and split them into a follow-up issue. Do not merge a red leg, and do not hide failures with `xfail`.

Outcome (2026-12-10): run 48461283046 found 576 failures and 25 errors; six CI runs in all (one a probe) brought the leg green (3460 passed, 37 skipped, 99% coverage, about 16 minutes). Two product bugs, both fixed in `src/`: `taskkill /F /T` missed a hook's children, because Git for Windows runs hooks under MSYS `sh` and its fork/exec leaves each program's Windows parent an exited stub (a probe step showed both `sleep.exe` orphans, with nonexistent parents, holding git's pipes for 60 s past a 1 s timeout). Each git now starts suspended inside its own job object (`gitrun._popen`), and `taskkill /T` remains the fallback. The second bug: a path on another drive made `os.path.relpath` raise, so commit reported it as `error` instead of refusing it as `outside`. Every other failure was a test assumption: text written without `newline=""`/`encoding="utf-8"`, hooks with CRLF, the runner's system `etc/gitconfig` (autocrlf) and `etc/gitattributes`, `*` in file names, System32's WSL `bash`, `/` in path assertions, and `sys.executable` unquoted in a hook. The eleven tree-kill tests that were skipped as POSIX-only now run on Windows. Open finding, not fixed: on a stock Git for Windows install, `attribute_source_problem` refuses every file, because `<prefix>/etc/gitattributes` carries `diff=astextplain` rules, unless the user sets `GIT_ATTR_NOSYSTEM=1`. Loosening that guard is a decision, not a port fix.

---

#### 8.3 Promote the proven checks to required ✅ Completed 2026-12-10

**Status: COMPLETE 2026-12-10**
**Model Tier: sonnet**
**Requirement Refs:** issue #245; A31; D83
**Depends On:** 8.1, 8.2
**Files Affected:**
- `SECURITY.md` (modify)
- `LAB_NOTEBOOK.md` (modify — baseline, A27, A31)

**Description:**

A required check cannot be added in the PR that creates its job, or that PR deadlocks (D28). Entry 072 records the method used last time: the branch-protection API, after a backup of the protection JSON. The five checks to promote are "Research SSE Tests (ubuntu-latest)", "Research SSE Tests (windows-latest)", "Sewing Patternlib Tests (ubuntu-latest)", "Sewing Patternlib Tests (windows-latest)" and "Document Repo Tests (windows-latest)".

**Tasks:**

1. [x] Wait until each of the five checks has passed on at least two runs on `main`.
2. [x] Take the exact names from a green `main` commit, never from this plan: `gh api repos/davistroy/claude-marketplace/commits/<sha>/check-runs --jq '.check_runs[].name'`.
3. [x] Back up: `gh api repos/davistroy/claude-marketplace/branches/main/protection > ~/backups/claude-marketplace-protection-<date>.json`, and record the path in the notebook.
4. [x] Add the five contexts with the API calls that Entry 072 used.
5. [x] Read the protection back and confirm 22 contexts.
6. [x] Update SECURITY.md and the notebook baseline; close issue #245 (`gh issue close 245 --comment "<what was promoted>"`); close A31; leave A27 open only for owner action O2.

**Acceptance Criteria:**

- [x] WHEN the protection API is read after the change THEN it SHALL list 22 contexts, including the five new names.
- [x] WHEN the next PR opens THEN all 22 required checks SHALL report on it.
- [x] WHEN anything goes wrong THEN the saved context list SHALL restore the previous 17 through the same API.

---

### Phase 8 Testing Requirements

- [x] Both new Windows legs pass on a PR and on at least two `main` runs before promotion.

### Phase 8 Completion Checklist

- [x] All work items complete
- [x] All tests passing
- [x] SECURITY.md and the notebook baseline show 22 required checks
- [x] No regressions introduced
- [x] Issue #245 closed; A31 closed; A27 reduced to owner action O2

### Definition of Done (Runnable)
<!-- BEGIN DOD -->

| Check | Command | Pass Criteria |
|-------|---------|---------------|
| patternlib suite (local) | `cd plugins/sewing/tools/patternlib && pytest tests/ -v -n auto --cov=patternlib --cov-branch --cov-report=term-missing && mypy src/ --ignore-missing-imports` | Exit code 0 (coverage floor 90) |
| document-repo suite (local) | `cd plugins/personal-plugin/tools/document-repo && pytest tests/ -v -n auto --cov=document_repo --cov-branch --cov-report=term-missing && mypy src/ --ignore-missing-imports` | Exit code 0 (coverage floor 90) |
| Windows legs on main | `gh run list --workflow test.yml --branch main --limit 2 --json conclusion,headSha` | Both runs concluded `success` after items 8.1 and 8.2 merged |
| Required checks | `gh api repos/davistroy/claude-marketplace/branches/main/protection --jq '.required_status_checks.contexts[]'` | 22 lines, including the five promoted names |
| Release integrity (after commit) | `git fetch origin && python3 scripts/check_version_bump.py --base origin/main` | Exit code 0 |
| Markdown (mirrors CI) | `npx markdownlint-cli@0.45.0 '**/*.md' --ignore 'node_modules/**' --ignore '.git/**' --ignore 'output/**' --ignore 'tests/fixtures/**'` | Exit code 0 |

<!-- END DOD -->

<!-- END PHASES -->

---

<!-- BEGIN TABLES -->

## Parallel Work Opportunities

| Work Item | Can Run With | Notes |
|-----------|--------------|-------|
| 3.1 | 3.2–3.5 | Closing PRs changes no files |
| 3.3 | 3.4, 3.5 | Workflow pins and pyproject files do not overlap; separate PRs |
| 4.1, 4.2, 4.3 | Each other | Three tools with no shared file; item 4.4 waits for all three |
| 8.1 | Phases 4–7 | Touches only the patternlib CI job and the sewing skill; start after Phase 3 |

Never give one file to two concurrent agents: two parallel agents once both reported PASS on one file while the tree kept neither change (Entry 068).

---

## Risk Mitigation

| Risk | Likelihood | Impact | Mitigation Strategy | Status |
|------|------------|--------|---------------------|--------|
| Phase 7 breaks the document-repo flow (skill flow plus ~147 commit tests change) | Med | High | One PR; end-to-end hostile-hook proof; key-set tests; rollback is a revert, which restores contract 2 | Open |
| A timeout or batching change makes verification pass a file it should fail | Med | High | Timeouts raise; per-helper timeout tests; `guard_mutants.py` at 0 result-changing survivors after Phases 5, 6 and 7 | Open |
| A default timeout is too short and fails valid work (4,096-token Claude calls, slow commit hooks) | Med | Med | Defaults derived from the largest call (visual-explainer 180 s, commit 300 s); each value is a named constant or setting | Open |
| Dependabot PRs conflict when merged out of order | Med | Low | Fixed order in item 3.2; `strict=false`, so no forced rebases; pyproject PRs batched in item 3.4 | Open |
| setup-python v7 changes behaviour in a job | Low | Med | Every use passes only `python-version` and `cache`; release notes re-read in item 3.3 | Open |
| Branch-protection change blocks merges | Low | High | Promote only checks green on `main`; never in the PR that creates a job; backup JSON first; restore the saved context list | Open |
| A deleted branch held unmerged work | Low | Med | Per-path content check before deletion; tip SHAs in the notebook; `refs/pull/N/head` keeps the commits | Open |
| The lockfile exemption ships a lockfile change unseen by users | Low | Low | By design: no skill installs from a lockfile (checked 2026-12-09); CI still audits every lockfile | Open |
| Read-only analysis moves large JSON through the orchestrator's context | High | Med | Measured (U8): about 183K tokens in and the same out on a 26-module repository. `put` cannot be scoped (U8), so records are saved as they arrive and compaction can drop them; a bounded relay that keeps reader output out of the orchestrator is follow-up work | Open |

---

## Unknowns Register

| ID | Unknown | Severity | Affects | Resolution Strategy | Status |
|----|---------|----------|---------|---------------------|--------|
| U1 | Does Dependabot open npm version PRs for a manifest with no lockfile? | Low | Item 2.5 | Check after the first weekly run; if nothing appears, add a lockfile with `npm install --package-lock-only` | Open |
| U2 | Does `git hash-object --stdin-paths` apply the same per-path filters as `--path`? | Medium | Item 6.3 | Write the test first; keep per-file hashing unless the test proves it | Resolved 2026-12-09: yes (`test_hash_object_stdin_paths_applies_the_filters_of_each_path_u2`, git 2.43: eol, clean filter, nested `.gitattributes`, C-quoted odd names); backstop batches it |
| U3 | How large is the document-repo Windows port? | Medium | Item 8.2 | Do it last; stop and split at twice the estimate | Resolved 2026-12-10: six CI runs; two product bugs fixed, the rest test assumptions (see 8.2 Outcome) |
| U4 | Exact wording of PERF-01..03 and SEC-04/SR-02 (the report is lost) | Low | Phases 6, 7 | Entry 074 and D79 are binding; Entry 079 records the inference | Accepted |
| U5 | Will Chocolatey's poppler render within the test tolerances? | Medium | Item 8.1 | Pin the version; widen a tolerance only with a written reason; conda-forge poppler as the fallback | Open |
| U6 | Can a plugin synced from the claude.ai account be removed locally? | Low | Owner action O1 | The owner checks the account's plugin settings | Open |
| U7 | Does `uv pip compile` of document-repo's dev extra audit cleanly in CI? | Low | Item 3.5 | Try it in the release PR; log the result | Open |
| U8 | How much JSON do the readers return, and does an agent's `tools` field accept a scoped Bash pattern? | Medium | Item 7.4 | Measure on a real repository; check the agent-field documentation before the fallback | Resolved 2026-12-10: 26 modules / 416 source files returned 850,162 characters (726,841 analyst + 123,321 synthesizer), about 183K tokens compact, over the 100K line. The `tools` field documents no scoped Bash (a `disallowedTools` specifier acts on the whole tool), and a plugin agent cannot name the tool's install path, so `put` was not built; see item 7.4 Notes |
| U9 | Does any CI job run `check_version_bump.py --self-test` today? | Low | Item 2.2 | Search `tests/` and both workflows; add a step if none does | Open |

---

## Success Metrics

- [ ] All 8 phases merged, each with every required check green.
- [ ] Issues #243, #244, #245 and #246 closed; A25 and A31 closed; A27 reduced to owner action O2; owner actions O1–O3 handed over.
- [ ] None of the 18 Dependabot PRs listed on 2026-12-09 still open.
- [ ] `pip-audit` clean on every tracked lockfile and on document-repo's dev extra.
- [ ] Required checks: 22.
- [ ] document-repo backstop over 1,000 synthetic files in under 60 seconds, with before and after numbers in the notebook.
- [ ] No subprocess call in task-sync or document-repo `src/` without a timeout (AST tests).

---

## Appendix: Requirement Traceability

| Requirement | Source | Phase | Work Item |
|-------------|--------|-------|-----------|
| Prime 1: notebook drift; archive plan v14 | 2026-12-09 prime | 1 | 1.1 (archive done in Entry 079) |
| Prime 2: stale branches | 2026-12-09 prime | 1 | 1.2 |
| Prime 3: task-sync `gh` has no timeout | 2026-12-09 prime | 4 | 4.1, 4.2, 4.3 |
| Prime 4: open Dependabot PRs; pydantic lockstep | 2026-12-09 prime | 3 | 3.1–3.5 |
| Prime 5: ruff scope, first-party list, root pytest config, audit gaps, root coverage | 2026-12-09 prime | 2, 3 | 2.1, 2.3, 2.4, 3.5 |
| Prime 6: README, SECURITY.md, slide-gen description | 2026-12-09 prime | 1 | 1.3, 1.4 |
| Prime 7: document-repo git calls without timeouts | 2026-12-09 prime | 5 | 5.1–5.5 |
| Prime 8: vendored Mermaid has no update watch | 2026-12-09 prime | 2 | 2.5 |
| Prime 9: document-repo PERF-01..03 | 2026-12-09 prime; Entry 074 | 6 | 6.1–6.5 |
| Prime 10: document-repo SEC-04 and SR-02, contract 3 | 2026-12-09 prime; Entry 074; D79 | 7 | 7.1–7.6 |
| Prime 11: A27 acceptance and Windows | 2026-12-09 prime; Entry 070 | 1, 8 | 1.1, 8.2; owner actions O2, O3 |
| Prime 11: A31 sewing Windows leg and promotion | 2026-12-09 prime; Entry 078 | 8 | 8.1, 8.3; owner action O1 |
| Prime 11: A25 exemption consequence | 2026-12-09 prime | 2 | 2.2 |
| D82: lockfiles exempt from the bump rule | Entry 079 | 2 | 2.2 |
| D83: Windows port in scope, then promotion | Entry 079 | 8 | 8.1, 8.2, 8.3 |
| D84: `examples/` no longer exempt | Entry 079 | 2 | 2.2 |
| Issue #243: summarize-feedback `find ~` fallback | GitHub | 1 | 1.5 |
| Issue #244: root CHANGELOG drift | GitHub | 1, 2 | 1.5 (entry), 2.2 (guard) |
| Issue #245: promote research-sse | GitHub | 8 | 8.3 |
| Issue #246: no-op `effort: high` in the planning template | GitHub | 1 | 1.5 |
| Finding: visual-explainer dev lock pins cryptography 49.0.0 | Entry 079 | 3 | 3.5 |
| Finding: Dependabot does not watch task-sync or research-sse | Entry 079 | 2 | 2.4 |
| Finding: `_base_mode` timeout would pass the mode check | Entry 079 | 5 | 5.4 |
| Finding: `--no-verify` comment names the wrong hooks | Entry 079 | 5 | 5.5 |
| Out of scope: issues #241 and #242 (paid experiments), #169–#171 (v2 ideas), the Windows laptop run | Entry 079 | — | Owner action O2 for the laptop run |

<!-- END TABLES -->

---

*Implementation plan generated by Claude on 2026-12-09 11:40:00*
*Source: /create-plan command*
