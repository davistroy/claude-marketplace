"""The explorer in a real browser (QA-03, LAB_NOTEBOOK E077).

``test_explorer_template.py`` runs ``app.js`` under node with a stub DOM, so Mermaid never draws
and the Content-Security-Policy is a string, not a rule anything enforces. These tests build the
explorer with the real template and the real builder, open it in headless Chromium through
Playwright, both from ``file://`` and from the loopback server the skill starts (the command is
read out of SKILL.md, so the two cannot drift), and check what actually happens:

- no payload runs: a sentinel that every payload names stays untouched, and no dialog opens;
- no CSP violation fires (a case may name violations it expects; none of the shipped cases do);
- every request goes to the explorer's own files, and a local beacon server receives nothing;
- no element, event-handler attribute or script URL lands in the page from the model;
- every valid diagram draws, and clicking a node opens its module.

Playwright and Chromium are dev-only (``pip install -e ".[dev]"``, then
``python -m playwright install chromium``). Without them the tests skip, except when
``DOCUMENT_REPO_BROWSER=1``: CI sets it in the Document Repo Tests job, where a missing browser
fails the job instead of turning these tests into silent skips.

The negative controls at the end build tampered copies of the template (no CSP, no Mermaid
``secure`` list, no label sanitizer, no escaping) and assert the same checks report the attack,
so a check that can no longer fail is caught.
"""

from __future__ import annotations

import os
import re
import shlex
import shutil
import subprocess
import sys
import threading
import time
import urllib.parse
from collections.abc import Callable, Iterator
from dataclasses import dataclass, field
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any, NoReturn

import pytest
from test_explorer_template import (
    LENSES,
    every_route,
    hostile_model,
    sample_model,
)

from document_repo.build import TEMPLATE_DIR, install_template, write_explorer_data

browser = pytest.mark.browser

#: ``DOCUMENT_REPO_BROWSER=1`` turns a missing Playwright or Chromium into a failure. Any other
#: value, or none, skips.
GATE_VAR = "DOCUMENT_REPO_BROWSER"
GATE_ON = "1"
SKILL_MD = TEMPLATE_DIR.parents[1] / "SKILL.md"
#: The only files the page may request: the four it loads and the page itself.
APP_FILES = ("index.html", "styles.css", "data/model.js", "vendor/mermaid.min.js", "app.js")
SERVER_ARG = "$TARGET/explorer"


# ---- gate ----------------------------------------------------------------------------------------


def browser_unavailable(reason: str) -> NoReturn:
    """Skip, or fail when ``GATE_VAR`` says the browser tests must run."""
    if os.environ.get(GATE_VAR) == GATE_ON:
        pytest.fail(f"{reason}; {GATE_VAR}={GATE_ON} requires the browser tests to run")
    pytest.skip(reason)


def import_playwright() -> Any:
    try:
        from playwright import sync_api
    except ImportError:
        browser_unavailable("playwright is not installed: pip install -e '.[dev]'")
    return sync_api


def launch_chromium(pw: Any, error: type[Exception]) -> Any:
    try:
        return pw.chromium.launch()
    except error as exc:
        first = str(exc).strip().splitlines()[0] if str(exc).strip() else type(exc).__name__
        browser_unavailable(
            f"Chromium for Playwright cannot start ({first}): python -m playwright install chromium"
        )


@pytest.fixture(scope="session")
def chromium() -> Iterator[Any]:
    sync_api = import_playwright()
    with sync_api.sync_playwright() as pw:
        instance = launch_chromium(pw, sync_api.Error)
        try:
            yield instance
        finally:
            instance.close()


# ---- the skill's loopback server -----------------------------------------------------------------


def server_command(skill_text: str) -> list[str]:
    """The argv of the one fenced ``bash`` block in SKILL.md that starts the loopback server."""
    blocks = re.findall(r"^[ \t]*```bash\n(.*?)^[ \t]*```", skill_text, flags=re.M | re.S)
    found = [b.strip() for b in blocks if "ThreadingHTTPServer" in b]
    if len(found) != 1:
        raise ValueError(f"expected one server block in SKILL.md, found {len(found)}")
    argv = shlex.split(found[0])
    if argv.count(SERVER_ARG) != 1 or argv[-1] != SERVER_ARG:
        raise ValueError(f"the server command must end with the {SERVER_ARG!r} argument: {argv}")
    return argv


@pytest.fixture
def serve() -> Iterator[Callable[[Path], str]]:
    """Start the SKILL.md server on an explorer directory; every server is stopped afterwards."""
    started: list[subprocess.Popen[str]] = []

    def start(explorer: Path) -> str:
        argv = server_command(SKILL_MD.read_text(encoding="utf-8"))
        argv[-1] = str(explorer)
        proc = subprocess.Popen(
            argv,
            cwd=explorer.parent,
            stdin=subprocess.DEVNULL,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            text=True,
            encoding="utf-8",
        )
        started.append(proc)
        line: list[str] = []
        stdout = proc.stdout
        assert stdout is not None
        reader = threading.Thread(target=lambda: line.append(stdout.readline()), daemon=True)
        reader.start()
        reader.join(30)
        port = line[0].strip() if line else ""
        assert port.isdigit(), f"the server printed {port!r}, not a port: {proc.poll()}"
        return f"http://127.0.0.1:{port}/"

    yield start
    for proc in started:
        proc.terminate()
        try:
            proc.wait(timeout=10)
        except subprocess.TimeoutExpired:
            proc.kill()
            proc.wait(timeout=10)
        assert proc.poll() is not None
        for stream in (proc.stdout, proc.stderr):
            if stream:
                stream.close()


# ---- beacon --------------------------------------------------------------------------------------


class Beacon:
    """A loopback HTTP server that records every request. The payloads point their URLs here."""

    def __init__(self) -> None:
        self.hits: list[str] = []
        hits = self.hits

        class Handler(BaseHTTPRequestHandler):
            def do_GET(self) -> None:
                hits.append(self.path)
                self.send_response(200)
                self.send_header("Content-Type", "text/css")
                self.send_header("Content-Length", "0")
                self.end_headers()

            def log_message(self, *args: object) -> None:
                pass

        self.server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        self.url = f"http://127.0.0.1:{self.server.server_address[1]}"
        self.thread = threading.Thread(target=self.server.serve_forever, daemon=True)
        self.thread.start()

    def close(self) -> None:
        self.server.shutdown()
        self.server.server_close()


@pytest.fixture(scope="session")
def beacon() -> Iterator[Beacon]:
    b = Beacon()
    yield b
    b.close()


# ---- fixtures: models ----------------------------------------------------------------------------

#: Sentinel names. ``pwnd(n)`` is a function; the hostile-model markers (``xss0``...) and
#: ``route`` are window getters. Each records its name when a payload reaches it.
SENTINEL = "pwnd"


def hostile_diagrams(beacon_url: str) -> list[dict[str, str]]:
    """Mermaid sources that try to run script or reach the beacon, as schema-valid diagrams.

    What each one meets in Mermaid 11.17.2 with the app's configuration (verified, E077):

    - ``katex-*``: KaTeX renders the label as math; the ``<img>`` is text. No script runs.
    - ``init-font``: Mermaid drops a ``fontFamily`` value holding ``}``/``@import`` itself; the
      app's ``secure`` list also locks the key.
    - ``init-themecss``: ``themeCSS`` is locked by the ``secure`` list. Without that list the CSS
      lands in the SVG ``<style>`` and the CSP blocks the image (``img-src``); without both, the
      beacon is hit (negative control).
    - ``front-matter-loose``, ``init-loose``: the ``secure`` list locks ``securityLevel`` and
      ``htmlLabels``, so strict mode stays on, the ``click ... javascript:`` link gets no href and
      DOMPurify strips ``onerror``.
    - ``label-img*``: strict mode alone KEEPS ``<img src>`` in a flowchart label, plain or
      markdown (DOMPurify allows img and strips only the handler), and Mermaid puts the label in
      the live page while it measures it, so the request starts inside ``render()``. The app's
      ``dompurifyConfig`` forbids the tag in the label sanitizer (D80), so nothing is requested,
      local (``x``) or remote (``/i``, ``/m``), even with the CSP removed. Without that config the
      local ``x`` loads from ``file://`` and only the CSP stops ``/i`` (negative controls).
    - ``label-svg-image``, ``label-svg-tags``, ``label-style-url``, ``label-input-image``,
      ``label-link``, ``label-media``, ``label-background-attr``, ``label-md-image``: every other
      way found to name a URL in a label (an SVG ``<image>``/``<feImage>``/``<use>``, a ``style``
      ``url()``, ``<input type=image>``, ``<link>``, ``poster``/``data``, a ``background``
      attribute, a markdown image). The app's sanitizer is an allow list (plain text markup and
      ``class`` only), so none of them survive. Without it, the ``style``, ``input`` and
      ``background`` ones load (found in review, E077 round 2).
    - ``label-markup``: allowed markup and a ``style`` statement still draw.
    - ``classdef-url``: the flowchart grammar rejects ``url(`` in a style value, so it fails to
      parse and takes the fallback path, like ``malformed``.
    """
    b = beacon_url
    img = f"<img src=x onerror={SENTINEL}"

    def node(label: str) -> str:
        return f'flowchart LR\n  a["{label}"] --> b'

    sources = {
        "katex-text": f"sequenceDiagram\n  A->>B: $$\\text{{{img}(1)>}}$$",
        "katex-raw": "sequenceDiagram\n  A->>B: $$<img src=x onerror=alert(1)>$$",
        "init-font": (
            f'%%{{init: {{"fontFamily": "x; }} @import url({b}/f)"}}}}%%\nflowchart LR\n  a --> b'
        ),
        "init-themecss": (
            f'%%{{init: {{"themeCSS": ".nodeLabel {{ background-image: url({b}/t); }}"}}}}%%\n'
            "flowchart LR\n  a --> b"
        ),
        "front-matter-loose": (
            f'---\nconfig:\n  securityLevel: loose\n---\nflowchart LR\n  a["{img}(2)>"] --> b'
        ),
        "init-loose": (
            '%%{init: {"securityLevel":"loose","htmlLabels":true}}%%\n'
            f'flowchart LR\n  a["{img}(3)>"] --> b\n  click a href "javascript:{SENTINEL}(4)"'
        ),
        "label-img": f'flowchart LR\n  a["{img}(5)>"] --> b["`**bold** {img}(6)>`"]',
        "label-img-remote": f'flowchart LR\n  a["<img src={b}/i>"] --> b',
        "label-img-md-remote": f'flowchart LR\n  a["`**bold** <img src={b}/m>`"] --> b',
        "label-svg-image": (
            f'flowchart LR\n  a["<svg><image href={b}/g width=9 height=9 /></svg>"] --> b'
        ),
        "label-style-url": node(
            f"<span style='background-image:url({b}/p1)'>s</span>"
            " <span style='background:url(y1)'>t</span>"
        ),
        "label-input-image": node(f"<input type=image src={b}/p2><input type=image src=y2>"),
        "label-link": node(f"<link rel=stylesheet href={b}/p3><link rel=prefetch href={b}/p4>"),
        "label-svg-tags": node(
            f"<svg><feImage href={b}/p5 /><a href=x><text>t</text></a><use href={b}/p6#x /></svg>"
        ),
        "label-media": node(f"<video poster={b}/p7 src=y3></video><object data={b}/p8></object>"),
        "label-md-image": node("`![alt](y4)`"),
        "label-background-attr": node(
            f"<table background={b}/p9><tr><td background=y5>t</td></tr></table>"
        ),
        "label-markup": node("<b>bold</b><br><i class=x>it</i> <code>c</code>")
        + "\n  style a fill:#f9f",
        "classdef-url": f"flowchart LR\n  a --> b\n  classDef c fill:url({b}/c)\n  class a c",
        "malformed": "flowchart LR\n  a -->",
    }
    return [{"id": k, "title": k, "mermaid": v} for k, v in sources.items()]


#: Diagrams of ``hostile_diagrams`` that Mermaid 11.17.2 cannot parse (the fallback path).
UNDRAWN_HOSTILE = {"classdef-url", "malformed"}


@dataclass
class Case:
    """One model to open, and what the checks allow for it."""

    name: str
    model: dict[str, Any]
    undrawn: set[str]
    #: Requests besides ``APP_FILES``, relative to the explorer.
    extra: set[str] = field(default_factory=set)
    #: (CSP directive, blocked URL) pairs that must fire: the policy blocking an attack.
    violations: set[tuple[str, str]] = field(default_factory=set)
    #: Whether ``console.warn`` from the app's diagram fallback is expected.
    fallback_warnings: bool = False
    #: Whether an ``<img>`` inside a drawn diagram is expected (``label-img``).
    diagram_images: bool = False


def sample_case() -> Case:
    return Case("sample", sample_model(), undrawn=set())


def hostile_case() -> Case:
    model, _ = hostile_model()
    # hostile_model() also turns line numbers into payload strings, to show the app does not trust
    # them. The schema requires integers, so the builder refuses that model; give the lines back
    # (the node harness in test_explorer_template.py keeps covering string line numbers).
    for flow in model["flows"]:
        for step in flow["steps"]:
            step["line_start"], step["line_end"] = 1, 2
    for module in model["modules"]:
        for item in module["interface"]:
            item["line"] = 1
    # Every diagram source is a payload string, so none of them parses.
    undrawn = {d["id"] for d in model["architecture"]["diagrams"]}
    return Case("hostile-model", model, undrawn=undrawn, fallback_warnings=True)


def diagrams_case(beacon_url: str) -> Case:
    model = sample_model()
    model["architecture"]["diagrams"] += hostile_diagrams(beacon_url)
    return Case(
        "hostile-diagrams",
        model,
        undrawn=set(UNDRAWN_HOSTILE),
        fallback_warnings=True,
    )


def build(root: Path, model: dict[str, Any], template: Path = TEMPLATE_DIR) -> Path:
    """Build an explorer the way ``document-repo build --template`` does."""
    explorer = root / "explorer"
    install_template(template, explorer)
    write_explorer_data(model, explorer / "data")
    return explorer.resolve()


# ---- the checks ----------------------------------------------------------------------------------

_MARKERS = hostile_model()[1]

INIT_SCRIPT = """
(() => {
  const ev = { violations: [], pwned: [], renders: 0 };
  Object.defineProperty(window, '__qa', { value: ev });
  window.%(sentinel)s = (n) => { ev.pwned.push('%(sentinel)s(' + n + ')'); };
  for (const name of %(names)s) {
    Object.defineProperty(window, name, { get() { ev.pwned.push(name); return undefined; } });
  }
  document.addEventListener('securitypolicyviolation',
    (e) => ev.violations.push([e.effectiveDirective, e.blockedURI]), true);
  document.addEventListener('DOMContentLoaded', () => {
    const view = document.getElementById('view');
    if (view) new MutationObserver(() => { ev.renders += 1; }).observe(view, { childList: true });
  });
})();
""" % {"sentinel": SENTINEL, "names": repr([*_MARKERS, "route"])}

# Everything in the page that the model could have planted: an event-handler attribute, a script
# URL, an element the app never writes, a link that goes somewhere unexpected.
AUDIT = r"""
({ repoUrl, images }) => {
  const out = [];
  const scriptUrl = /^\s*(javascript|data|vbscript):/i;
  for (const el of document.querySelectorAll('*')) {
    for (const a of el.attributes) {
      if (/^on/i.test(a.name)) out.push(`<${el.localName} ${a.name}>`);
      const urlAttr = /^(href|xlink:href|src|action|formaction|srcdoc|data)$/i.test(a.name);
      if (urlAttr && scriptUrl.test(a.value)) {
        out.push(`<${el.localName} ${a.name}="${a.value.slice(0, 60)}">`);
      }
    }
  }
  if (document.scripts.length !== 3) out.push(`${document.scripts.length} <script> elements`);
  if (document.querySelector('base')) out.push('<base>');
  const view = document.getElementById('view');
  const foreign = ['img', 'image', 'svg', 'math', 'script', 'style', 'link', 'meta', 'base',
    'iframe', 'frame', 'object', 'embed', 'form', 'input', 'button', 'textarea', 'video', 'audio',
    'source',
    'picture', 'template'].join(', ');
  for (const el of view.querySelectorAll(foreign)) {
    const diagram = el.closest('.mermaid-out');
    if (!diagram) { out.push(`<${el.localName}> outside a diagram`); continue; }
    if (el.localName === 'img' && !images) out.push('<img> in a diagram');
    if (el.localName === 'image' && !images) out.push('<image> in a diagram');
    if (/^(script|iframe|frame|object|embed|form|base|meta|link)$/.test(el.localName)) {
      out.push(`<${el.localName}> in a diagram`);
    }
  }
  for (const a of document.querySelectorAll('a[href]')) {
    const h = a.getAttribute('href');
    const blob = typeof repoUrl === 'string' && repoUrl
      && h.startsWith(repoUrl.replace(/\/+$/, '') + '/blob/');
    const ok = h.startsWith('#/') || h.startsWith('../') || blob;
    if (!ok) out.push(`<a href="${h.slice(0, 80)}">`);
  }
  return out;
}
"""

DIAGRAMS_SETTLED = """
() => Array.from(document.querySelectorAll('#view figure.diagram'))
  .every((f) => f.querySelector('.mermaid-out') || f.querySelector('p.warn'))
"""

DIAGRAM_STATE = """
() => ({
  figures: Array.from(document.querySelectorAll('#view figure.diagram'))
    .map((f) => !!f.querySelector('.mermaid-out')),
  svgs: document.querySelectorAll('#view .mermaid-out > svg').length,
  warnings: document.querySelectorAll('#view p.warn').length,
  text: document.getElementById('view').textContent.includes('could not be drawn'),
})
"""

FALLBACK_WARNING = "[explorer] mermaid render failed"


@dataclass
class Report:
    problems: dict[str, list[str]] = field(default_factory=dict)

    def add(self, kind: str, item: str) -> None:
        self.problems.setdefault(kind, []).append(item)

    def text(self) -> str:
        return "\n".join(f"{k}: {v}" for k, v in self.problems.items())


def _norm(url: str) -> str:
    return urllib.parse.urldefrag(url)[0]


def exercise(chromium: Any, base: str, case: Case, beacon: Beacon) -> Report:
    """Open the explorer at ``base`` and visit every route in both lenses. Collect problems."""
    report = Report()
    allowed = {base + f for f in APP_FILES} | {base + f for f in case.extra}
    blocked = {url for _, url in case.violations}
    repo_url = case.model["meta"].get("repo_url")
    routes = list(dict.fromkeys(every_route(case.model)))
    violations: set[tuple[str, str]] = set()
    beacon.hits.clear()
    for lens in LENSES:
        context = chromium.new_context()
        page = context.new_page()
        page.add_init_script(INIT_SCRIPT)
        where = {"route": "load"}
        requests: list[tuple[str, str]] = []
        failed: list[str] = []
        console: list[tuple[str, str, str]] = []

        def label(lens: str = lens, where: dict[str, str] = where) -> str:
            return f"{where['route']} ({lens})"

        page.on("request", lambda r, label=label: requests.append((_norm(r.url), label())))
        page.on("requestfailed", lambda r: failed.append(_norm(r.url)))
        page.on("response", lambda r: failed.append(_norm(r.url)) if r.status >= 400 else None)
        page.on("console", lambda m, label=label: console.append((m.type, m.text, label())))
        page.on("pageerror", lambda e, label=label: report.add("page error", f"{label()}: {e}"))

        def on_dialog(d: Any, label: Callable[[], str] = label) -> None:
            report.add("script ran", f"{label()}: dialog {d.type} {d.message!r}")
            d.dismiss()

        page.on("dialog", on_dialog)
        try:
            page.goto(base + "index.html#/qa-start")
            page.click(f'[data-lens="{lens}"]')
            for route in routes:
                where["route"] = route
                before = page.evaluate("() => window.__qa.renders")
                page.evaluate("(h) => { location.hash = h; }", route)
                page.wait_for_function("(n) => window.__qa.renders > n", arg=before, timeout=10000)
                if route == "#/architecture":
                    page.wait_for_function(DIAGRAMS_SETTLED, timeout=30000)
                    check_diagrams(page, case, f"{route} ({lens})", report)
                for item in page.evaluate(
                    AUDIT, {"repoUrl": repo_url, "images": case.diagram_images}
                ):
                    report.add("injected", f"{route} ({lens}): {item}")
            page.wait_for_timeout(250)
            qa = page.evaluate("() => window.__qa")
            for name in qa["pwned"]:
                report.add("script ran", f"({lens}): sentinel {name}")
            violations |= {(d, _norm(u)) for d, u in qa["violations"]}
            entries = page.evaluate(
                "() => performance.getEntriesByType('resource').map((e) => e.name)"
            )
            requests += [(_norm(u), f"resource entry ({lens})") for u in entries]
        finally:
            context.close()
        for url, at in requests:
            if url not in allowed and url not in blocked:
                report.add("request", f"{at}: {url}")
        unexpected_failed = [u for u in failed if u not in allowed and u not in blocked]
        expected_failed = [u for u in failed if u in allowed - {base + f for f in APP_FILES}]
        for u in unexpected_failed:
            report.add("request", f"failed ({lens}): {u}")
        if any(u in {base + f for f in APP_FILES} for u in failed):
            report.add("request", f"an app file failed to load ({lens}): {failed}")
        for kind, text, at in console:
            if kind == "warning" and case.fallback_warnings and text.startswith(FALLBACK_WARNING):
                continue
            if kind == "error" and expected_failed and text.startswith("Failed to load resource"):
                continue
            if kind == "error" and any(f"'{u}' violates" in text for u in blocked):
                continue
            if kind in {"error", "warning"}:
                report.add("console", f"{at}: {kind} {text[:200]}")
    for v in sorted(violations - case.violations):
        report.add("csp violation", f"{v}")
    for v in sorted(case.violations - violations):
        report.add("expected violation missing", f"{v}")
    time.sleep(0.2)
    for hit in beacon.hits:
        report.add("beacon", hit)
    return report


def check_diagrams(page: Any, case: Case, where: str, report: Report) -> None:
    state = page.evaluate(DIAGRAM_STATE)
    ids = [d["id"] for d in case.model["architecture"]["diagrams"]]
    if len(state["figures"]) != len(ids):
        report.add("draw", f"{where}: {len(state['figures'])} figures for {len(ids)} diagrams")
        return
    undrawn = {i for i, drawn in zip(ids, state["figures"]) if not drawn}
    if undrawn != case.undrawn:
        report.add("draw", f"{where}: not drawn {sorted(undrawn)}, expected {sorted(case.undrawn)}")
    if state["svgs"] != len(ids) - len(case.undrawn) or state["warnings"] != len(case.undrawn):
        report.add("draw", f"{where}: {state['svgs']} svg, {state['warnings']} warnings")
    if not case.undrawn and state["text"]:
        report.add("draw", f"{where}: 'could not be drawn' shown")


# ---- tests: gate and server command (no browser needed) ------------------------------------------


@pytest.mark.parametrize("value", [GATE_ON, None, "", "0", "true", "yes", f" {GATE_ON}", "2"])
def test_gate_fails_only_when_required(monkeypatch: pytest.MonkeyPatch, value: str | None) -> None:
    if value is None:
        monkeypatch.delenv(GATE_VAR, raising=False)
    else:
        monkeypatch.setenv(GATE_VAR, value)
    expected = pytest.fail.Exception if value == GATE_ON else pytest.skip.Exception
    with pytest.raises(expected):
        browser_unavailable("no browser")


@pytest.mark.parametrize("required", [True, False])
def test_missing_playwright_fails_only_when_required(
    monkeypatch: pytest.MonkeyPatch, required: bool
) -> None:
    monkeypatch.setitem(sys.modules, "playwright", None)
    monkeypatch.setenv(GATE_VAR, GATE_ON if required else "0")
    expected = pytest.fail.Exception if required else pytest.skip.Exception
    with pytest.raises(expected, match="playwright is not installed"):
        import_playwright()


@pytest.mark.parametrize("required", [True, False])
def test_missing_chromium_fails_only_when_required(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, required: bool
) -> None:
    sync_api = import_playwright()
    monkeypatch.setenv("PLAYWRIGHT_BROWSERS_PATH", str(tmp_path / "no-browsers"))
    monkeypatch.setenv(GATE_VAR, GATE_ON if required else "0")
    expected = pytest.fail.Exception if required else pytest.skip.Exception
    with sync_api.sync_playwright() as pw, pytest.raises(expected, match="cannot start"):
        launch_chromium(pw, sync_api.Error)


def test_server_command_is_the_isolated_skill_one_liner() -> None:
    argv = server_command(SKILL_MD.read_text(encoding="utf-8"))
    assert argv[:4] == ["python3", "-I", "-S", "-c"], argv
    assert "ThreadingHTTPServer" in argv[4] and '"127.0.0.1"' in argv[4]
    assert argv[5:] == [SERVER_ARG]


@pytest.mark.parametrize(
    "text",
    [
        "no block",
        "```bash\necho hi\n```\n",
        "```bash\npython3 -c 'ThreadingHTTPServer' \"$TARGET/explorer\"\n```\n" * 2,
        "```bash\npython3 -c 'ThreadingHTTPServer' \"$TARGET/other\"\n```\n",
        "```bash\npython3 -c 'ThreadingHTTPServer' \"$TARGET/explorer\" extra\n```\n",
    ],
)
def test_server_command_refuses_drift(text: str) -> None:
    with pytest.raises(ValueError):
        server_command(text)


# ---- tests: the explorer in Chromium -------------------------------------------------------------

MODES = ["file", "loopback"]


def open_base(mode: str, explorer: Path, serve: Callable[[Path], str]) -> str:
    return explorer.as_uri() + "/" if mode == "file" else serve(explorer)


@browser
@pytest.mark.parametrize("mode", MODES)
@pytest.mark.parametrize("which", ["sample", "hostile-model", "hostile-diagrams"])
def test_explorer_is_inert_in_chromium(
    chromium: Any,
    beacon: Beacon,
    serve: Callable[[Path], str],
    tmp_path: Path,
    mode: str,
    which: str,
) -> None:
    case = {
        "sample": sample_case,
        "hostile-model": hostile_case,
        "hostile-diagrams": lambda: diagrams_case(beacon.url),
    }[which]()
    explorer = build(tmp_path, case.model)
    report = exercise(chromium, open_base(mode, explorer, serve), case, beacon)
    assert not report.problems, report.text()


@browser
@pytest.mark.parametrize("mode", MODES)
def test_clicking_a_diagram_node_opens_its_module(
    chromium: Any, serve: Callable[[Path], str], tmp_path: Path, mode: str
) -> None:
    model = sample_model()
    explorer = build(tmp_path, model)
    base = open_base(mode, explorer, serve)
    components = model["architecture"]["components"]
    assert components, "the fixture must have components to click"
    context = chromium.new_context()
    try:
        page = context.new_page()
        for comp in components:
            page.goto(base + "index.html#/overview")
            page.evaluate("() => { location.hash = '#/architecture'; }")
            page.wait_for_function(DIAGRAMS_SETTLED, timeout=30000)
            node = page.locator(f"#view g.node[id*='-flowchart-{comp['id']}-']")
            assert node.count() == 1, comp["id"]
            node.click()
            expected = f"#/modules/{comp['module_ids'][0]}"
            page.wait_for_function("(h) => location.hash === h", arg=expected, timeout=10000)
            module = next(m for m in model["modules"] if m["id"] == comp["module_ids"][0])
            # The hash changes first; the hashchange listener then renders the module page.
            page.wait_for_function(
                "(n) => (document.querySelector('#view h1') || {}).textContent?.startsWith(n)",
                arg=module["name"],
                timeout=10000,
            )
    finally:
        context.close()


# ---- negative controls ---------------------------------------------------------------------------
# Each control tampers with a copy of the template and asserts the checks above report the attack.
# If a control stops tripping, the corresponding check has lost the power to fail.

CSP_META = '<meta http-equiv="Content-Security-Policy"'
SECURE_LIST = re.compile(r"\n[ \t]*secure: \[[^\]]*\],")
ESC_LINE = "const esc = (s) => String(s == null ? '' : s).replace(/[&<>\"']/g, (c) => ESC[c]);"


def drop_csp(template: Path) -> None:
    index = template / "index.html"
    lines = index.read_text(encoding="utf-8").splitlines(keepends=True)
    kept = [line for line in lines if CSP_META not in line]
    assert len(kept) == len(lines) - 1, "the CSP meta line was not found exactly once"
    index.write_text("".join(kept), encoding="utf-8", newline="")


def drop_secure_list(template: Path) -> None:
    app = template / "app.js"
    text, n = SECURE_LIST.subn("", app.read_text(encoding="utf-8"))
    assert n == 1, "the Mermaid secure list was not found exactly once"
    app.write_text(text, encoding="utf-8", newline="")


LABEL_SANITIZER = "        dompurifyConfig: LABEL_SANITIZER,\n"
INERT_STRIP = ("    t.content.querySelectorAll(URL_TAGS)", "    t.content.querySelectorAll('*')")


def drop_label_sanitizer(template: Path) -> None:
    app = template / "app.js"
    text = app.read_text(encoding="utf-8")
    assert text.count(LABEL_SANITIZER) == 1, "the Mermaid dompurifyConfig line was not found once"
    app.write_text(text.replace(LABEL_SANITIZER, ""), encoding="utf-8", newline="")


def drop_inert_strip(template: Path) -> None:
    """Keep the inert parse, skip both removal passes of layer 2."""
    app = template / "app.js"
    text = app.read_text(encoding="utf-8")
    for line in INERT_STRIP:
        assert text.count(line) == 1, f"{line.strip()!r} was not found exactly once"
        text = text.replace(line, line.replace("t.content", "[] || t.content", 1))
    app.write_text(text, encoding="utf-8", newline="")


def identity_esc(template: Path) -> None:
    app = template / "app.js"
    text = app.read_text(encoding="utf-8")
    assert text.count(ESC_LINE) == 1, "esc() was not found exactly once"
    app.write_text(
        text.replace(ESC_LINE, "const esc = (s) => String(s == null ? '' : s);"),
        encoding="utf-8",
        newline="",
    )


CONTROLS = {
    # (tampers, case, problems that must be reported as (kind, substring))
    "no-csp-no-secure-list": ([drop_csp, drop_secure_list], "hostile-diagrams", [("beacon", "/t")]),
    "no-secure-list": ([drop_secure_list], "hostile-diagrams", [("csp violation", "/t")]),
    # The label sanitizer is the only layer that acts before Mermaid measures a label.
    # Keeping the drawn-SVG removal does not help: the request starts inside render().
    "no-label-sanitizer": (
        [drop_label_sanitizer],
        "hostile-diagrams",
        [
            ("csp violation", "/i"),
            ("csp violation", "/m"),
            ("csp violation", "/p1"),
            ("csp violation", "/p2"),
            ("request", "/x"),
        ],
    ),
    "no-label-sanitizer-no-csp": (
        [drop_label_sanitizer, drop_inert_strip, drop_csp],
        "hostile-diagrams",
        [("beacon", "/i"), ("beacon", "/m"), ("beacon", "/p1"), ("beacon", "/p2")],
    ),
    "identity-esc": (
        [identity_esc],
        "hostile-model",
        [("injected", "onerror"), ("csp violation", "script-src")],
    ),
    "identity-esc-no-csp": ([identity_esc, drop_csp], "hostile-model", [("script ran", "xss")]),
}


@browser
@pytest.mark.parametrize("control", list(CONTROLS))
def test_negative_control_trips(
    chromium: Any, beacon: Beacon, tmp_path: Path, control: str
) -> None:
    tampers, which, expected = CONTROLS[control]
    template = tmp_path / "template"
    shutil.copytree(TEMPLATE_DIR, template)
    for tamper in tampers:
        tamper(template)
    case = diagrams_case(beacon.url) if which == "hostile-diagrams" else hostile_case()
    explorer = build(tmp_path / "out", case.model, template)
    report = exercise(chromium, explorer.as_uri() + "/", case, beacon)
    for kind, needle in expected:
        found = report.problems.get(kind, [])
        assert any(needle in item for item in found), f"{control}: no {kind} with {needle!r}\n" + (
            report.text()
        )


@browser
def test_diagram_labels_request_nothing_without_the_csp(
    chromium: Any, beacon: Beacon, tmp_path: Path
) -> None:
    """D80: the label sanitizer alone stops every image request, local or remote."""
    template = tmp_path / "template"
    shutil.copytree(TEMPLATE_DIR, template)
    drop_csp(template)
    case = diagrams_case(beacon.url)
    explorer = build(tmp_path / "out", case.model, template)
    report = exercise(chromium, explorer.as_uri() + "/", case, beacon)
    assert not report.problems, report.text()


def inject_into_drawn_svg(template: Path, beacon_url: str) -> None:
    """Make Mermaid's render() return extra URL-loading tags, as a future Mermaid bug might."""
    extra = (
        f'<image href="{beacon_url}/s" width="9" height="9"/>'
        f'<foreignObject width="9" height="9"><img src="{beacon_url}/f"/>'
        f'<div style="background:url({beacon_url}/c)">c</div></foreignObject>'
    )
    wrapper = (
        "\n;(() => { const m = window.mermaid; const render = m.render.bind(m);\n"
        "  m.render = async (...a) => { const o = await render(...a);\n"
        "    return { ...o, svg: o.svg.replace(/<\\/svg>\\s*$/, "
        f"{extra!r} + '</svg>') }}; }}; }})();\n"
    )
    vendor = template / "vendor" / "mermaid.min.js"
    vendor.write_text(vendor.read_text(encoding="utf-8") + wrapper, encoding="utf-8", newline="")


@browser
@pytest.mark.parametrize("strip", [True, False], ids=["strip", "no-strip-control"])
def test_drawn_svg_loses_url_loading_tags(
    chromium: Any, beacon: Beacon, tmp_path: Path, strip: bool
) -> None:
    """D80, second layer: tags in the drawn SVG itself are removed before it joins the page."""
    template = tmp_path / "template"
    shutil.copytree(TEMPLATE_DIR, template)
    drop_csp(template)
    inject_into_drawn_svg(template, beacon.url)
    if not strip:
        drop_inert_strip(template)
    case = Case("sample", sample_model(), undrawn=set())
    explorer = build(tmp_path / "out", case.model, template)
    report = exercise(chromium, explorer.as_uri() + "/", case, beacon)
    hits = report.problems.get("beacon", [])
    if strip:
        assert not report.problems, report.text()
    else:
        for path in ("/s", "/f", "/c"):
            assert any(path in h for h in hits), f"{path}\n" + report.text()
