# Mermaid version watch

This manifest exists only so Dependabot can watch the Mermaid build vendored at
`plugins/personal-plugin/skills/document-repo/templates/explorer/vendor/mermaid.min.js`.
It gives weekly version pull requests and npm security alerts. Nothing installs
or runs it. It lives outside `templates/explorer/` because `build.py` copies
that tree into every repository the tool documents.

`tests/test_vendor_watch.py` requires the version here to equal the
`mermaid@X.Y.Z` recorded in the vendored `vendor/README.md`. A Dependabot pull
request that raises this version therefore turns the root tests red until the
file is re-vendored.

To upgrade, follow the upgrade steps in `vendor/README.md`: download the new
`dist/mermaid.min.js`, update the version and sha256 there, then run
`tests/test_explorer_template.py` and `tests/test_explorer_browser.py`. The
browser test must be re-run: it replays hostile diagrams against the new build,
and the sanitizer allow list (D80, Entry 077) depends on what Mermaid parses,
strips or fetches. Then set the version in `package.json` to match.
