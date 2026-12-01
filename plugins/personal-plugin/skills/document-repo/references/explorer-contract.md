# Explorer contract

The explorer is a fixed app in the skill's `templates/explorer/`. `build --template` copies it into `<target>/explorer/` (everything except the top-level `data/`) and then writes `explorer/data/`. Every run that reaches Phase 4 copies it again. `build` first refuses (exit 2) a directory it did not make. It accepts one whose `data/state.json` is exactly the file a build writes (below) with a `model_hash` that matches `model.json`, or one that holds only byte-for-byte copies of template files. It also refuses any file in `data/` other than the four below and Markdown, and any symlink. `build` makes this check before it writes anything, with or without `--template`. Phase 0 runs the same check with `explorer-status`, which also reports in `ignored` which of the files above a `.gitignore` rule would keep out of a commit (see "Ignored files" in commit-protocol.md).

Ownership is decided by content. `manifest_hash`, when present, is checked the same way as `model_hash`, so a manifest that does not match makes the directory not ours. `model_hash` is compared with the hash of `model.json` parsed and serialised again as `build` writes it, so a CRLF checkout (Git for Windows' `core.autocrlf`) or a hook that re-indents JSON keeps the explorer ours. The check reads `state.json` first and hashes the raw `model.json` in chunks before it parses anything, and it never parses a `model.json` over 64 MiB (such a file is ours only by its exact bytes), so a large file in someone else's `explorer/` costs no memory. A change to the model's values or key order does not: then `state.json` no longer vouches for the directory, nothing in it is exempt, and `build` refuses it. Two cases end there, and both fail closed:

- A merge that takes `model.json` (or `manifest.json`) from one side and `state.json` from the other. Restore both from one side (`git checkout <side> -- explorer/data`), or move `explorer/` aside and run a full rebuild.
- A file the repository's owner customised under a template file's name (`explorer/app.js`, say). The next build overwrites it, and it is exempt from verification like the rest of the app. Never customise those files; keep the repository's own files under other names, where they are judged and never overwritten. Never edit it inside a target repo: change the template in the plugin and run again.

| File in `explorer/data/` | Written by | Holds |
|--------------------------|------------|-------|
| `model.json` | `build` | The canonical model. Agents read this one. |
| `model.js` | `build` | `window.PROJECT_MODEL = {...};`, the same model with every non-ASCII character escaped. The page loads it with `<script src>`, because a browser will not `fetch` a JSON file from a page opened over `file://`. |
| `manifest.json` | `build --repo` | `{"manifest_version", "source_commit", "entries"}`: one `{"path", "mode", "oid"}` per tracked entry of `source_commit`, sorted by path, except the files a build writes under `explorer/` (a target's own file there is listed like any other, so `changes` reports it as a commit base would). Blob ids survive a squash or rebase merge, so `changes` and `remap` read the documented files by id when the commit is gone. While the commit is still here, the manifest must equal its tree, or both refuse. Validated strictly: closed key sets, full lowercase ids of the commit's hash length, modes git writes, safe relative paths, sorted and unique. |
| `state.json` | `build` | `source_commit`, `schema_version`, `model_hash` (SHA-256 of `model.json` as `build` serialises it: two-space indent, non-ASCII kept, one final newline), `generated_at`, and `manifest_hash` (SHA-256 of `manifest.json` as `build` writes it, ASCII with two-space indent) when the build wrote a manifest. A state without `manifest_hash` is a build's too (an explorer from before manifests), but then no `manifest.json` may sit beside it. `changes` reads it in update mode. |

## When the explorer is kept local

When a `.gitignore` rule keeps `explorer/data/` out of git and the owner chooses **Keep the explorer local**, Phase 4 does not commit the directory. `document_repo keep-local` then writes `explorer/.gitignore`: a header comment, one comment line per rule of the owner's that ignored the explorer (`file:line:pattern`), and `*`. Git then ignores every untracked file in `explorer/`, so the tree is clean, the final backstop passes, and the next run's clean-tree check passes. Three things follow:

- The file records the rules because, once it exists, `git check-ignore` only reports its own `*`. `explorer-status` prints them as `kept_local.rules`, and lists in `kept_local.gone` the ones whose pattern is no longer in its file (the owner removed it, so this file alone keeps the explorer local). The file is exactly what `keep-local` writes: an `explorer/.gitignore` with any other content is a file of the repository's own, and the directory is `foreign`.
- `*` ignores untracked files only. Files HEAD already tracks (an older run committed the app without its data) stay tracked and show as modified when a build changes them. That is why Phase 4 step 7 commits `tracked` first. The committed explorer stays without its data, which `explorer-status` reports as `incomplete`.
- Every file in the directory is ignored, so `git clean -fdq` removes nothing from it. The partial-build message says `-fdqx` then.

To publish the explorer later, the owner adds the negation lines to `.gitignore` and deletes `explorer/.gitignore`.

## What each view reads

Routes are hash routes. `#/modules/<id>`, `#/tours/<id>`, `#/glossary/<term>` and `#/paths/<id>` open one item; the same route without the last part lists them.

| Route | Shows | Reads |
|-------|-------|-------|
| `#/overview` | Name, tagline, purpose, users, capabilities, tech stack, setup steps, commands, cards for the reading paths | `meta.repo_name`, all of `project`, `paths[].id`, `.title`, `.audience` |
| `#/architecture` | Summary, every diagram, a card per component, the connection list | `architecture.*`, `modules[].name` |
| `#/modules` | A card per module, with a "not analyzed" tag where it applies | `modules[]` |
| `#/modules/<id>` | Purpose, interface table, invariants, dependencies, "Used by", key files, tours, terms | `modules[]`. "Used by" lists the modules whose `dependencies.internal` names this one. Tours are the flows with a step whose `file` lies under the module's `path` (the root module `.` owns top-level files only). Terms are the glossary entries whose `module_ids` hold this id. |
| `#/tours`, `#/tours/<id>` | Each flow, step by step, with file and line links and snippets | `flows[]` |
| `#/glossary`, `#/glossary/<term>` | Terms in two groups, sorted alphabetically. With `<term>`, the page scrolls to that term and highlights it. | `glossary[]` |
| `#/paths`, `#/paths/<id>` | The reading paths, then rules, traps, do-not-touch paths and commands for agents | `paths[]`, `agent_notes` |
| `#/search/<q>` | Matches, 100 at most | Project name, tagline and purpose; capabilities; component names and descriptions; module name, path, purpose, interface names and descriptions, invariants; flow titles, summaries, step titles, step text and files; glossary terms and definitions |

Search does not index `agent_notes`, `paths`, `key_files`, `signature`, `tech_stack` or `run`. A term that appears only there cannot be found.

## What the data must satisfy

1. **Both lenses are filled.** The reader switches between "What it does" (`functional`) and "How it works" (`technical`) at any time. A lens object with an empty `technical` falls back to `functional`. A capability does not, so an empty capability text renders empty.
2. **Backticks make inline code. Nothing else is markup.** Every value is HTML-escaped, so `<b>`, `**bold**` and `[a link](x)` appear literally. Backticks are interpreted in: tagline, purpose, capability text, tech-stack role, run setup step, architecture summary, component description, connection label, module purpose, interface description, invariants, key-file role, flow summary, step text, glossary definition, path-step note, and agent rules, traps and reasons. They are not interpreted in names, titles, audiences, `signature`, `snippet`, command labels and commands.
3. **Snippets and signatures show in the technical lens.** The functional lens folds a snippet under "Show the code" and hides `signature`.
4. **`meta.repo_url` decides whether files are links.** When it is an `http(s)` URL, a file reference links to `<repo_url>/blob/<meta.source_commit>/<file>#L<line>`, which is GitHub's URL shape and may not resolve on another forge. The commit must be pushed for the link to work. After a squash merge GitHub usually keeps it reachable through the PR's `refs/pull/<n>/head`; other forges may not, and the manifest does not change the links. When `repo_url` is `null` or anything else, the path shows as plain text. The rule that derives `repo_url` is in `model-schema.md`.
5. **A `doc` step in `paths[]` links to `../<ref_id>`**, relative to `explorer/index.html`, so it opens the file in the repo. The tool does not check that the file exists.
6. **`modules[].path` and every `file` are normalised** (no leading `./`, no trailing `/`), because the explorer matches them as plain prefixes.
7. **Glossary references match exactly.** A path step that names a glossary term must use the term's spelling. The validator rejects a model where it does not. Without that check, the link would open the glossary with every term listed and none highlighted.

## Diagrams

Mermaid 11.17.2 draws each `architecture.diagrams[].mermaid` source in the browser, with `securityLevel: 'strict'`.

1. **Write a `flowchart`.** Only flowchart nodes become clickable.
2. **Node ids equal component ids** (or module ids). Mermaid names each node element `<render id>-flowchart-<node id>-<n>`. The app removes the render id it chose, reads `<node id>`, and looks it up in `architecture.components[].id`, then in `modules[].id`. A click opens the component's first module. A component with no modules scrolls to its card. A node id that matches neither is drawn but not clickable. A hyphenated id such as `src-api` works.
3. **Do not use `%%{init: ...}%%`, a front-matter `config:` block, or `click` lines.** The app locks `theme`, `themeCSS`, `themeVariables`, `fontFamily`, `altFontFamily`, `darkMode`, `htmlLabels`, `securityLevel` and the size limits in a `secure` list, so an `init` directive that sets them is ignored. Strict mode disables `click`.
4. **Do not set fixed colours.** The app picks Mermaid's default or dark theme from the browser's colour scheme when the page loads, and a hard-coded light fill is unreadable in dark mode.
5. **Keep the syntax plain.** Put spaces around arrows. Use labels that are plain text. Avoid a component id that Mermaid reads as a keyword, such as `end`; give that component another id.
6. A diagram that fails to render does not stop the page. The Architecture view shows "This diagram could not be drawn, so its source is shown" and writes a console warning.

## What the page enforces

`index.html` carries a Content-Security-Policy: `default-src 'none'; script-src 'self'; style-src 'self' 'unsafe-inline'; img-src 'self' data:; font-src 'self'; base-uri 'none'; form-action 'none'`. The page loads four local files (`styles.css`, `data/model.js`, `vendor/mermaid.min.js`, `app.js`). No inline script and no `eval` can run, so no value in the model can become script, and no diagram can make the page request a URL. Mermaid's strict mode alone keeps an `<img src>` inside a flowchart label and strips only its event handlers, and Mermaid puts the label in the live page while it measures it. So `app.js` gives Mermaid a `dompurifyConfig` allow list: a label keeps plain text markup (`b`, `i`, `em`, `strong`, `code`, `br`, `p`, `span` and similar), the MathML that KaTeX labels render to, and the `class` attribute, and nothing else. No tag, `src`, `background` or `style` attribute in a label can name a URL. The key is locked in the `secure` list (D80). As a second layer, `app.js` parses each drawn SVG in an inert `<template>` and, before the SVG joins the page, removes every URL-loading tag and every URL attribute (`src`, `href`, `background`, `poster`, ...) unless it points inside the SVG (`#id`), plus any `style` attribute with an outside `url()`, `image-set`, `@` or a backslash. The CSP is the third layer: `img-src 'self' data:` blocks a remote `src`. It does not block a local one, because on `file://` Chromium counts any local file as `'self'`. `tests/test_explorer_browser.py` checks all of this in headless Chromium, with the CSP and with it removed.

## Acceptance for every run

Open the page served from `127.0.0.1` (SKILL.md Phase 4 step 4; the Chrome extension refuses `file://`) and check:

- The console shows 0 errors.
- Every route in the table renders.
- The Architecture view draws every diagram, with no "could not be drawn" message. A bad diagram logs a warning, not an error, so look at the page.
- Clicking a diagram box opens its module.
- Every request goes to that same `127.0.0.1` origin. Read the page's `performance.getEntriesByType('resource')` as well as the network tool, because the tool only sees requests made after its first call.
