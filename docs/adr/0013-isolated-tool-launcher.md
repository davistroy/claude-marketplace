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
   3. exits 2 when the interpreter is inside the current git work tree;
   4. only then, if `NEEDS_SITE` is true, runs `site.main()`, so site-packages and `.pth` files load only from an interpreter already shown to be outside the repository (under `-I` the user site stays off);
   5. inserts its own `src` (from the resolved `__file__`) at `sys.path[0]` and runs the package with `runpy.run_module(PACKAGE, run_name="__main__", alter_sys=True)`.
2. **One canonical text, one copy per tool.** The copies are byte-identical except a marked constants block: `PACKAGE` and `NEEDS_SITE`. `NEEDS_SITE` is true exactly when the tool's `pyproject.toml` declares runtime dependencies. `tests/test_tool_launchers.py` (the repo-level `Run Tests` job) asserts the equality and checks both constants against the tool. bpmn-plugin carries its own copy (ADR-0004).
3. **The interpreter check covers what `site` will load.** It checks the resolved executable, the executable's own directory, a `pyvenv.cfg` directory beside it or one level up (on macOS also `__PYVENV_LAUNCHER__`), and `sys.prefix`, `exec_prefix`, `base_prefix` and `base_exec_prefix`. A venv's `python` is usually a symlink to a base install, and under `-S` the prefixes name that base install, so checking only the resolved executable and the prefixes (document-repo's first launcher) passes an in-repo venv; `site.main()` would then run its `.pth`. Found and fixed in A30, with a test that builds a real venv.
4. **Skills find the tool from their own base directory** (the loader's "Base directory for this skill" line, then `$CLAUDE_PLUGIN_ROOT`, else stop), never with `find ~ ... | head -1`, which can pick a dev checkout or an older copy. A reference that dispatched subagents read gets the resolved plugin directory passed in the prompt.
5. **Every other local Python carries `-I`** (`-I -S` when stdlib-only); dependency checks are `python -I -c "import x"`. `PYTHONPATH=` is forbidden. Commands that run remotely (`ssh`, `docker exec`, `docker run`) are out of scope: their current directory is not the user's.
6. **A repo-wide lint enforces it.** `scripts/check_python_invocations.py` runs as a step in the existing `Validate Plugins (official CLI)` job (no new required check) and in the pre-commit hook. It scans plugin skills, agents, references and commands, fails on `PYTHONPATH=` and on any local `python`/`python3`/`python3.N` in command position without `-I` among its leading flags, and keeps a short exact-line allowlist for remote lines that do not say so and for one repo-owned script. Negative-tested in `tests/test_check_python_invocations.py`.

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

- A planted `json.py`, a package with the tool's name, `PYTHONPATH`, the user site and an in-repo venv's `.pth` can no longer supply code to any bundled tool (each proven by a per-tool `tests/test_launcher.py`).
- research-sse prints its own exit-code contract (`--exit-codes`), so the research-topic preflight reads the tool rather than importing it.
- Regressions fail CI, not a review.

### Negative

- `pip install --user` packages are invisible to the tools and the dependency checks; users install into the interpreter's own site-packages.
- A user whose only Python is a venv inside the repository they are working in must deactivate it.
- If `git` is missing or fails (for example a `safe.directory` refusal), the work-tree check cannot run and the launcher proceeds; for stdlib-only tools this is harmless because site-packages never load.

### Neutral

- Six copies of one file; the equality test makes drift a test failure.
- `python -m <package>` still works for development and tests; skills never use it.

## References

- LAB_NOTEBOOK E073 (document-repo launcher, rounds 1-3), E074 (A30 findings), E076 (this design and its results), D78.
- ADR-0002 (tools run from source, amended here), ADR-0004 (plugin encapsulation), ADR-0010 (task-sync).
- `plugins/*/tools/*/run.py`, `tests/test_tool_launchers.py`, `scripts/check_python_invocations.py`.
