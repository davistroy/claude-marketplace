# ADR-0013: Bundled Python Tools Start Through an Isolated Launcher

**Date:** 2026-11-30
**Status:** Accepted
**Amends:** [ADR-0002](0002-python-tools-from-source.md) (the invocation pattern; tools still run from source)
**Deciders:** Troy Davis (D78, LAB_NOTEBOOK E074; design E076)

## Context

ADR-0002 ran every bundled tool as `PYTHONPATH="$TOOL_SRC" python -m <package>`. Skills also ran `python -c "import x"` dependency checks and `python3 - <<PY` stdin scripts. In `-m`, `-c` and stdin modes Python puts the **current directory first on `sys.path`, ahead of `PYTHONPATH` and the standard library**. A skill's current directory is usually the user's repository, or a target repository it was pointed at, so a `json.py` there, or a package with the tool's name, runs in place of the real code.

**E073 found it live in document-repo.** A target repository holding a top-level `document_repo/` or `json.py` replaced the verifier: the contract check exited 0 and `verify` returned a forged `ok: true` for any edit. Every one of about 28 call sites in that skill was exposed. The fix there was `python3 -I run.py`, a launcher that adds only the tool's own `src`. The next review found that `-I` alone is not enough: **site-packages and their `.pth` files load before any script runs**, so a `.pth` in an active target venv ran first and forged `verify` again. Round 3 moved every call to `python3 -I -S` and made `run.py` refuse an interpreter inside the current git work tree.

**E074 found the same exposure everywhere else** (A30): 49 live call sites over five more tools (task-sync and research-sse are stdlib-only; visual-explainer, feedback-docx-generator and bpmn2drawio need site-packages), every `python -c` dependency check, task-sync's stdin preflight, research-sse's exit-code gate (`-c` plus `PYTHONPATH`, which cannot work under `-I`), research-topic's JSON parsing, explain-project, spec-to-prototype, slide-gen's dynamic injection and several other skills and agents. Nothing enforced either pattern. A local proof: a `json.py` in the current directory breaks `python3 -m json.tool`; `-I` stops it.

The tools that need packages cannot simply take `-S`. **D78** (owner, 2026-11-30): they refuse an interpreter inside the current work tree, like document-repo, accepting that `pip install --user` packages are not seen under `-I`.

## Decision

1. **Every bundled tool ships `run.py` beside `src/`, and skills run it as `python3 -I -S "$TOOL" ...`** (keeping the skill's existing interpreter name, `python` or `python3`, so `allowed-tools` grants still match). In order, `run.py`:
   1. exits 2 below Python 3.10;
   2. exits 2 unless `sys.flags.isolated` and `sys.flags.no_site` are both set;
   3. exits 2 when the interpreter belongs to the directory tree being worked on (point 3), or when `NEEDS_SITE` is set and the current directory cannot be resolved or `sys.executable` is empty;
   4. only then, if `NEEDS_SITE` is true, runs `site.main()`, so site-packages and `.pth` files load only from an interpreter already shown to be outside the repository (under `-I` the user site stays off);
   5. for `--check-deps` (the only argument) imports each module in `REQUIRES` and `OPTIONAL`, prints `{"required": {name: bool}, "optional": {name: bool}}` and exits 0, or 3 when a required module is missing; otherwise inserts its own `src` (from the resolved `__file__`) at `sys.path[0]` and runs the package with `runpy.run_module(PACKAGE, run_name="__main__", alter_sys=True)`. **How a caller recognises a refusal:** exit 2 together with a stderr line that starts with the tool's package name and `refuses to run`. Exit 2 alone is not unique (argparse usage errors and document-repo's own failures also exit 2), so callers do not branch on the code alone: they stop at their Setup or version gate, show stderr, and never fall back to another interpreter. `--check-deps` exits 3 for a missing required module; the launcher changes no tool exit code.
2. **One canonical text, one copy per tool.** The copies are byte-identical except a marked constants block: `PACKAGE`, `NEEDS_SITE`, `REQUIRES` and `OPTIONAL`. `NEEDS_SITE` is true exactly when the tool's `pyproject.toml` declares runtime dependencies; `REQUIRES` names one importable module per runtime dependency (empty exactly when `NEEDS_SITE` is false) and `OPTIONAL` one per optional-extra package. `tests/test_tool_launchers.py` (the repo-level `Run Tests` job) asserts the equality and checks the constants against the tool; each tool's `tests/test_launcher.py` runs `--check-deps` in that tool's CI job, so a wrong module name fails there. bpmn-plugin carries its own copy (ADR-0004).
3. **The interpreter check covers what `site` will load, and needs no git.** Candidates: the executable as given and resolved, its directory, a `pyvenv.cfg` folder beside it or one level up (what `site.venv()` reads; on macOS also `__PYVENV_LAUNCHER__`), and `sys.prefix`, `exec_prefix`, `base_prefix`, `base_exec_prefix`. A candidate is "under" a directory when any of its ancestors (unresolved and resolved) is the same file by `os.path.samestat`, so symlinks and case-insensitive file systems (`EVIL/.VENV` from `evil`) cannot dodge it. Two rules (A30 round 4):
   - **Repository rule.** Every ancestor of the resolved current directory that holds a `.git` entry (directory or file) is a root, not just the nearest, so a submodule's `.git` file or a nested repository does not hide an outer one. The walk stops below `$HOME` when the current directory is under it, and goes to `/` otherwise. If no root is found below `$HOME` and `$HOME` itself holds `.git`, `$HOME` is the root: that is the owner's own dotfiles repository, and a repository cannot plant `~/.git`. No candidate may lie under a root.
   - **Virtual-environment rule.** A venv root (the `pyvenv.cfg` folder, or `prefix`/`exec_prefix` differing from `base_prefix`) may not lie under the current directory or under any ancestor of it strictly below `$HOME` (an unpacked archive that ships a venv, even with the session in a subdirectory). A base install under the current directory runs, so a pyenv or uv Python works from `~` or `/`, and a tool venv under `~` works from a project elsewhere.
   - If the current directory cannot be resolved, or `sys.executable` is empty (`site` then derives the `pyvenv.cfg` search from the current directory, e.g. after `exec -a`), a `NEEDS_SITE` tool refuses; a stdlib-only tool goes on, because it never loads site-packages.
   - History: document-repo's first launcher checked only the resolved executable and the prefixes (passes a symlinked venv under `-S`, round 1); round 1 used `git rev-parse` (failed open whenever git failed, and ran an activated venv's `bin/git`, round-1 review F2-F4); rounds 2-3 used only the nearest `.git` (hidden by a nested one, second review F1).
   - **This rule is defence in depth, not a guarantee.** A venv shipped in a repository can make `bin/python` a shell script that runs its own code and then `exec`s a real Python; the launcher then sees a clean base `sys.executable`, and no check inside Python can see what ran before it. So an *activated* hostile venv cannot be defended against from inside the launcher. What the rule does stop is a venv the user built inside the tree that has picked up a planted `.pth`. Standalone or conda installs whose prefix is outside git (or under `$HOME` but not under the current directory's chain) are not detected, nor is a venv above a non-git current directory that is outside `$HOME`.
4. **Skills find the tool from their own base directory** (the loader's "Base directory for this skill" line, then `$CLAUDE_PLUGIN_ROOT`, else stop), never with `find ~ ... | head -1`, which can pick a dev checkout or an older copy. A reference that dispatched subagents read gets the resolved plugin directory passed in the prompt.
5. **Dependency checks go through the launcher** (`python -I -S "$TOOL" --check-deps`), never `python -I -c "import x"`: that form keeps the current directory off the path but loads site-packages, and an activated in-repo venv's `.pth`, before anything is checked (A30 round-1 review F1). **Every other local Python carries `-I`** (`-I -S` when stdlib-only, such as `-m http.server`). `PYTHONPATH=` is forbidden. Commands that run remotely (`ssh`, `docker exec`, `docker run`) are out of scope: their current directory is not the user's.
6. **A repo-wide lint enforces it.** `scripts/check_python_invocations.py` runs as a step in the existing `Validate Plugins (official CLI)` job (no new required check) and in the pre-commit hook. It scans plugin skills, agents, references and commands (shell and untagged fences, inline code, `!` injections), cuts the shell text into simple commands outside quotes, skips assignments, keywords and wrappers (`env`, `sudo`, `xargs`, `nice`, `timeout`, `uv run`, `exec`, ...), looks inside `bash -c`/`sh -c`, and fails on `PYTHONPATH=` and on any local `python`, `python3`, `python3.N[t]`, `pypy3` or `py -3` without `-I` among its leading flags, whatever follows it (script, `-m`, `-c`, heredoc, pipe or nothing). Its allowlist holds whole lines, compared after stripping whitespace only (remote lines that do not say so, and one repository-owned script); an edited line fails again and an unused entry fails. Known false positive: `-E -s -P` is flagged; write `-I`. Negative-tested in `tests/test_check_python_invocations.py`, including the pre-A30 corpus.
7. **Scope: only `run.py`-launched bundled tools get the interpreter check.** The guarantees above hold for the seven bundled tools: visual-explainer, feedback-docx-generator, task-sync, research-sse and document-repo (personal-plugin), bpmn2drawio (bpmn-plugin) and patternlib (sewing). Two skills deliberately run the user's own interpreter with their own packages and are not bundled tools: slide-gen `build-cfa-deck` (its python-pptx check is a `!` injection that runs at skill load, and its build script runs as `python3 -I .tmp/build_cfa_deck.py` with the same interpreter) and `explain-project`'s external `doc_builder` (`python -I -m doc_builder`). They get `-I`, which keeps the current directory and `PYTHONPATH` out, but no launcher: if the user activates a hostile repository's own venv, that venv's `.pth` runs, exactly as it would for any command the user runs. Inventing a launcher for third-party code was rejected; the scope is stated here and in CLAUDE.md.

## Alternatives Considered

### `-I` only (document-repo's round-2 launcher)

Closes the current-directory and `PYTHONPATH` paths with one flag. **Rejected:** site-packages load before the script, so a `.pth` in an active target venv runs first; E073's round-2 review forged `verify` that way. A check inside `run.py` cannot help, because it runs after the `.pth`.

### `-I -S` with site directories appended to `sys.path` by hand, skipping `.pth` files

Would keep `.pth` code from running at all, even from a trusted interpreter. **Rejected:** editable installs, namespace packages and some wheels depend on `.pth` processing, so tools would break in ways that differ by machine. Refusing an in-repo interpreter, then running the real `site.main()`, keeps the normal import behaviour of a trusted interpreter.

### Allow an in-repo venv interpreter for the tools that need packages

Easiest for users who install into a project venv. **Rejected by D78:** the target repository would own the interpreter and its site-packages, which no flag can isolate; a hostile repo's venv could run code before the tool.

### One shared launcher across plugins

A single file would need no copy-equality test. **Rejected:** ADR-0004 keeps each plugin self-contained, so bpmn-plugin cannot import from personal-plugin. Copies plus an equality test give the same single source of truth without a cross-plugin dependency.

## Consequences

### Positive

- **The guarantee:** every bundled tool started through `run.py` is isolated from the current directory, `PYTHONPATH` and the user site: a planted `json.py`, a package with the tool's name, `PYTHONPATH`/`PYTHONSTARTUP` and `pip install --user` packages cannot supply code to it, including its dependency check (proven by each tool's `tests/test_launcher.py`). That held under every attack in two adversarial reviews. The refusal of an interpreter that belongs to the tree (point 3) is defence in depth on top: it stops a user-built venv inside the tree with a planted `.pth`, but not an activated hostile venv whose `bin/python` is a wrapper script.
- research-sse prints its own exit-code contract (`--exit-codes`), so the research-topic preflight reads the tool rather than importing it.
- Regressions fail CI, not a review.

### Negative

- `pip install --user` packages are invisible to the tools and the dependency checks; users install into the interpreter's own site-packages.
- A user whose only Python is a venv inside the repository they are working in must deactivate it.
- **Trade-off:** inside a repository, everything under any of its `.git`-holding ancestors (below `$HOME`) is refused; outside one, only a virtual environment under the current directory or its ancestors below `$HOME`. If `$HOME` is itself a git work tree (a dotfiles repo) and no repository lies between it and the current directory, every interpreter under `~` (pyenv, uv) is refused: that is the owner's own repository, and running from a project directory with its own `.git`, or with a Python outside `~`, fixes it. A tool venv under the current directory or its ancestors below `$HOME` is refused (for example `~/.venvs/tools` while working from `~`); from a project elsewhere it runs.
- If the current directory cannot be resolved (deleted, no permission), stdlib-only tools proceed without the interpreter check; `NEEDS_SITE` tools refuse.

### Neutral

- Seven copies of one file; the equality test makes drift a test failure.
- `python -m <package>` still works for development and tests; skills never use it.

## References

- LAB_NOTEBOOK E073 (document-repo launcher, rounds 1-3), E074 (A30 findings), E076 (this design and its results), D78.
- ADR-0002 (tools run from source, amended here), ADR-0004 (plugin encapsulation), ADR-0010 (task-sync).
- `plugins/*/tools/*/run.py`, `tests/test_tool_launchers.py`, `scripts/check_python_invocations.py`.
