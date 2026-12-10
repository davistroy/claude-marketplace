# Update mode (`--update`)

Use when Phase 0's `explorer-status` prints `ours` and the code changed after the commit it names. An update re-analyses only the modules whose files changed, rewrites only the doc sections that depend on them, and leaves every existing comment alone.

The inputs are in `$TARGET/explorer/data/`: `state.json` (`source_commit`, the commit the docs describe), `model.json` (the base model) and `manifest.json` (every documented file at that commit, by blob id). If `state.json` or `model.json` is missing, there is nothing to update from: offer a full run. The manifest is what lets an update run after the docs branch was squash- or rebase-merged: the commit is then gone, but the merged tree holds the same blobs. An explorer built before manifests has none (its `state.json` has no `manifest_hash`) and needs `source_commit` in the history. If Phase 0 says `foreign` after a merge that took `model.json` and `state.json` from different sides, explorer-contract.md says how to recover.

Every command below uses `$TARGET`, `$TOOL`, `$SKILL_DIR` and `$RUN_DIR` for brevity. Shell variables do not persist between Bash calls, so set each one again at the top of every command, or write the literal paths. Step 1 prints `RUN_DIR`: use that literal path from then on, because the timestamp in it cannot be rebuilt.

## Steps

1. **Start a new run directory.** The skill's Setup does this step. Never reuse an old one. `assemble` prefers a file in the run directory over the base model: a leftover `system.json` would replace the base model's system sections, and a leftover `modules/<id>.json` would replace a module with its old line numbers. The previous model comes from the committed `explorer/data/model.json` (step 8), not from an old run directory. `$TARGET/.document-repo/.gitignore` holds `*`, so a run directory never dirties the tree. Old run directories can stay.

   ```bash
   mkdir -p "$TARGET/.document-repo"
   printf '*\n' > "$TARGET/.document-repo/.gitignore"
   RUN_DIR="$TARGET/.document-repo/run-$(date -u +%Y%m%dT%H%M%SZ)"
   mkdir -p "$RUN_DIR/modules" "$RUN_DIR/comments" "$RUN_DIR/docs"
   echo "$RUN_DIR"
   ```

2. **Preflight as usual** (SKILL.md Phase 0, the same steps as a full run). The tree must be clean. Phase 0 step 4 takes the lock and creates the branch with `python3 -I -S "$TOOL" begin --repo "$TARGET" --run-dir "$RUN_DIR" --branch docs/document-repo-update-<YYYYMMDD>`, never `git switch -c` (SKILL.md, "The run lock", lists its output keys; a refusal is one stderr line and exit 2, so stop). Run step 3 at once. Phase 0 step 6 only proposes commands: none runs before the gate (step 9), and the baseline runs after it, before step 10. `changes` reads only committed state, but it refuses a dirty tree.

3. **Find the changes.**

   ```bash
   python3 -I -S "$TOOL" changes --repo "$TARGET" > "$RUN_DIR/changes.json"
   ```

   `--repo` must be the top level of the git work tree. `--explorer-dir` defaults to `<repo>/explorer`. When `state.json` has `manifest_hash`, `changes` compares HEAD's tree with `manifest.json` and never needs `source_commit` to exist; otherwise it diffs `source_commit..HEAD`. Exit 0 prints the report below. Exit 2 means the tool refused to answer; stderr says why.

   | Message contains | Meaning and action |
   |------------------|--------------------|
   | `is not in this repository's history` | An explorer without a manifest, and its `source_commit` was rebased or squashed away. Tell the user and offer a full run. |
   | `does not match the manifest_hash`, `describes commit`, or `is invalid` after a `manifest.json` path | `manifest.json` and `state.json` do not belong together (a merge took them from different sides, or someone edited one). explorer-contract.md says how to recover; otherwise offer a full run. |
   | `does not match the tree of source_commit` | `source_commit` is still in the history, and `manifest.json` disagrees with its tree: the manifest was edited or comes from another tree. The manifest is trusted only once the commit is gone, never over it. Do not edit it back by hand: restore `explorer/data` from git, or offer a full run. `remap --manifest` refuses the same way. |
| `no source_commit`, `not a full commit hash`, a missing `state.json` or `model.json` | The state cannot drive an update. Offer a full run. |
   | `working tree is not clean` | Commit or stash, then run again. |
   | `repo must be the top level` | Pass the directory from `git rev-parse --show-toplevel`. |
   | `assume-unchanged`, `skip-worktree`, or `differs from HEAD although git status reports a clean tree` | Git is hiding edits to a file. The message gives the git command that clears it. Run it, then run `changes` again. |
   | `attributes outside any commit` | An attributes file no commit holds (`.git/info/attributes`, an untracked, flagged or edited `.gitattributes`, a per-user one) would decide how files are read. Show the user the file it names; run again once it is committed, restored or removed. |

   The report has exactly the keys below. A key not in this table means the tool and this text come from different versions: stop, as "Tool output keys" in SKILL.md says.

   | Report key | Meaning |
   |------------|---------|
   | `since`, `head` | The two full commit hashes compared. `since` may no longer exist (a squash merge); it is a label then. |
   | `anchor` | `manifest` when the base was `manifest.json`, `commit` when it was `source_commit` |
   | `changed_files` | `{"status", "path"}` per changed file, using git's status letter and, for a rename, the new path. With `anchor` `manifest`, a rename is a `D` of the old path and an `A` of the new one, and `T` is a change between file, symlink and submodule. It leaves out comment-only edits, Markdown files and the explorer output (the files a build writes, in an explorer a build made: see commit-protocol.md). |
   | `comment_only_files` | Files edited in comments only, proven by the verifier. They are not changes. |
   | `removed_files` | Deleted paths |
   | `affected_modules` | Every module that owns a changed path. Modules that share a path are all listed. A rename lists the module it left and the one it entered. |
   | `unmapped_files` | Added or modified files that no module path claims, a rename by its new path. This includes a modified file in a directory the model never covered. The root module (path `.`) claims top-level files only. |
   | `before_blobs` | `{path: blob id}` for each changed file that existed at the base, by its new path. `git diff <blob> HEAD:<path>` shows the change without the base commit. Commenters get it as `{BEFORE_BLOBS}`. |
   | `missing_blobs` | Changed files whose recorded blob is not in the object store (the file changed again on the docs branch before the merge). They could not be proven comment-only, so they count as changed and their modules are in `affected_modules`. Always empty for `anchor` `commit`. Name them in the report. |

4. **If `affected_modules` and `unmapped_files` are both empty and `removed_files` is empty**, no module needs analysis. If `comment_only_files` is non-empty, people edited comments by hand, so line numbers moved: do steps 5 and 8 with no module records and no `system.json` (`files` is not needed in step 5), then the gate in step 9, then step 12. Nothing is written before the gate approves. Otherwise tell the user the docs are current and stop: run `end --abort` as "Stopping" in SKILL.md says, so the original branch is checked out again and no lock is left.

5. **Write `$RUN_DIR/modules.final.json`** from the base model's `modules[]`: one `{"id", "path", "files"}` entry each, with the same `id` and `path`. Set `files` to the non-skipped files in a fresh inventory that the module owns by longest path prefix. Use the inventory from preflight (Phase 0), and run `modules` on it as in a full run.

   - **New modules.** Group `unmapped_files` by directory. Take a new module for each group from the fresh `modules` proposal, or widen an existing module's `path` when the files belong to it. Check each new `id` against the existing ids and add `-2`, `-3` until it is free.
   - **Dropped modules.** Drop a module only when all its files are in `removed_files`.

6. **Re-analyse** every module in `affected_modules` and every new module, with the module analyst prompt, dispatched as `personal-plugin:document-repo-reader` (SKILL.md, "Agent dispatch": never `general-purpose`), and save each reply as `$RUN_DIR/modules/<id>.json`. A module without a record is not re-analysed: `assemble` takes it from the base model. If an analyst for an affected module fails twice, `assemble` keeps the old base-model record for it, not a `not_analyzed` stub (a new module with no record does become a stub). Report that module as "documented from the previous run" at the gate and in the run report.

7. **Decide on synthesis.** Run the synthesizer again only when an affected module's `interface` or `dependencies` differ from the base model's, or a module was added or removed. Dispatch it as a reader too, save its reply as `$RUN_DIR/system.json`, give it the base model and tell it to keep what is still true. Its `system.json` replaces all six system sections as a whole; `assemble` does not merge. Skip synthesis otherwise. With no `system.json` in the run directory, `assemble` reuses the base model's sections.

   A dropped module that components, glossary terms or `dependencies.internal` still name fails validation in step 8. That is a signal to run synthesis.

8. **Move the base model's line numbers to HEAD, then assemble with it.** Human comment-only edits may have shifted them.

   ```bash
   cp "$TARGET/explorer/data/model.json" "$RUN_DIR/base-model.json"
   python3 -I -S "$TOOL" remap --model "$RUN_DIR/base-model.json" --repo "$TARGET" --to HEAD --manifest "$TARGET/explorer/data/manifest.json"
   python3 -I -S "$TOOL" assemble --run-dir "$RUN_DIR" --repo "$TARGET" --base-model "$RUN_DIR/base-model.json"
   ```

   Leave out `--manifest` when `changes.json` says `anchor` `commit` (no manifest): `remap` then reads `source_commit` itself. With it, the old side of each file is the blob the manifest records, so the squashed-away commit is not needed. `remap` rewrites its model in place and prints `{"warnings": [...]}`. Put the warnings in the report. A warning that names a file in an affected module means a flow step points at code that changed beyond added lines, so its numbers are approximate. Treat that as a reason to run synthesis. A warning that a recorded blob is missing means that file's numbers were left as they were: its module is in `affected_modules` and is re-analysed. `remap` exits 2 on an invalid base model, for example one with another `schema_version`, a manifest the `state.json` beside it does not vouch for (`--manifest` must name `explorer/data/manifest.json` itself), or one built with another model; offer a full run. `assemble` exits 1 and lists validation errors, as in a full run. Fix the module records or `system.json`, then run it again.

9. **Gate.** First check that nothing touched the target, as Phase 1 step 6 of SKILL.md says: `git -C "$TARGET" --no-optional-locks status --porcelain -uall` must print nothing, or stop before the gate. The plan lists only the affected and new modules, the files to comment, the doc sections to rewrite, any module documented from the previous run, and the proposed commands, each verbatim with its source, as the Gate in SKILL.md shows them. Ask as that Gate does, the command pick included: approval before any write and before any proposed command runs. **Stop** runs `end --abort`. After approval, and before step 10, run the Baseline in SKILL.md with the approved commands only.

10. **Comments** (Phase 2). Comment the files in `changed_files` whose status is not `D` and that belong to an affected or new module, plus every file of a new module. Skip `comment_only_files`. Give each commenter `since` from `changes.json`, so it comments only items that are new or whose code changed. Existing comments are never touched. Verify, test and commit per module through the commit protocol (`references/commit-protocol.md`), and run the branch backstop, as in a full run. After the backstop, remap `$RUN_DIR/model.json` to HEAD, as in a full run.

11. **Docs** (Phase 3). First fold in the traps, as Phase 3 step 1 of SKILL.md says, and run `traps` without `--before`. The base model can lack traps an earlier run never folded in, and `$RUN_DIR/base.txt` would list only the lines this run's commenters added. Every `Traps:` comment in the tracked files is listed instead, and the merge rule drops the ones `agent_notes.traps` already holds: the base model's, which `assemble` reuses when there is no `system.json` and the synthesizer keeps when it runs (step 7). Write these sections and no others:

    | Section | Rewrite when |
    |---------|--------------|
    | `module` in an affected or new module's README | always |
    | `repo-map` in the root README | a module was added or removed, or a re-analysed module's purpose changed |
    | `agents` in `AGENTS.md` | synthesis ran, a module was added or removed, a re-analysed module's purpose or entry points changed, or the fold-in added a trap or changed one |
    | `overview`, `quick-start` and `explorer` in the root README; `architecture`; `glossary` | synthesis ran |

    Writing a section whose text did not change produces no git diff, so an uncertain case costs nothing. A removed module leaves its README behind, because the tool cannot delete a section. List it in the report as stale.

12. **Explorer** (Phase 4). Remap the assembled model to HEAD, then build. After step 10 only Markdown has changed, so no line moves; when step 10 was skipped, this remap is the one that counts:

    ```bash
    python3 -I -S "$TOOL" remap --model "$RUN_DIR/model.json" --repo "$TARGET" --to HEAD
    python3 -I -S "$TOOL" build --model "$RUN_DIR/model.json" --explorer-dir "$TARGET/explorer" --template "$SKILL_DIR/templates/explorer" --repo "$TARGET" --run-dir "$RUN_DIR"
    ```

    The step-12 `remap` takes no `--manifest`: this model was assembled in this run, at a commit that exists. `build` writes a new `state.json` whose `source_commit` is that commit and a new `manifest.json` for it, so the next update starts from here, even after a squash merge. Then run the no-network check, commit `explorer/` through the commit protocol (skip the commit when the explorer is kept local, as Phase 4 steps 6 and 7 in SKILL.md say), and finish as in a full run, final backstop included.
