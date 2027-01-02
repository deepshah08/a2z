#!/usr/bin/env python3
"""
Playwright regression test & benchmark for single scoped KaTeX boot pass.

Verifies across all 10 topic pages and both core runtimes (shared/v1/core.js
and shared/v2/core.js) that:
1. No topic page or pipeline/scaffold.js contains an inline onload handler
   calling renderMathInElement.
2. OS.boot() scopes KaTeX traversal to `main, .hero` (never `document.body`
   when those containers exist) and runs at most once per container.
3. Math-free topics (os-fundamentals) make 0 renderMathInElement calls.
4. Every topic page renders the exact expected count of `.katex` elements
   (including hero caption math on systems-performance and visualizer math on
   cfa-l2-quants and networks-fundamentals).
5. Both shared/v1/core.js and shared/v2/core.js fall back to document.body
   only when neither `main` nor `.hero` exists, and guard the load fallback
   so KaTeX runs at most once.
"""

from __future__ import annotations

import functools
import http.server
import json
import os
import pathlib
import re
import shutil
import sys
import threading
from contextlib import contextmanager

ROOT = pathlib.Path(__file__).resolve().parent.parent

EXPECTED_KATEX_COUNTS = {
    "computer-architecture": 27,
    "os-fundamentals": 0,
    "systems-performance": 13,
    "networks-fundamentals": 9,
    "garbage-collection": 2,
    "storage-engines": 6,
    "erasure-coding": 61,
    "distributed-systems": 30,
    "system-design": 26,
    "cfa-l2-quants": 232,
}

INSTRUMENT_INIT_SCRIPT = """
(() => {
  window.__katexCalls = [];
  window.__katexTargets = [];
  let _fn = undefined;
  Object.defineProperty(window, 'renderMathInElement', {
    configurable: true,
    enumerable: true,
    get() { return _fn; },
    set(val) {
      if (typeof val === 'function') {
        _fn = function(elem, opts) {
          const before = document.querySelectorAll('.katex').length;
          const nodes = elem && elem.querySelectorAll ? elem.querySelectorAll('*').length : 0;
          const t0 = performance.now();
          const ret = val.apply(this, arguments);
          const dt = performance.now() - t0;
          const after = document.querySelectorAll('.katex').length;
          const dupIndex = window.__katexTargets.indexOf(elem);
          window.__katexTargets.push(elem);
          window.__katexCalls.push({
            tag: elem ? elem.tagName : null,
            cls: elem && elem.className ? String(elem.className) : '',
            isMain: Boolean(elem && elem.matches && elem.matches('main')),
            isHero: Boolean(elem && elem.matches && elem.matches('.hero')),
            isDuplicateTarget: dupIndex !== -1,
            nodes,
            before,
            after,
            added: after - before,
            ms: Number(dt.toFixed(2)),
          });
          return ret;
        };
      } else {
        _fn = val;
      }
    },
  });
})();
"""


class _QuietHandler(http.server.SimpleHTTPRequestHandler):
    def log_message(self, format: str, *args: object) -> None:
        pass


@contextmanager
def serve_repo():
    handler = functools.partial(_QuietHandler, directory=str(ROOT))
    server = http.server.ThreadingHTTPServer(("127.0.0.1", 0), handler)
    port = server.server_address[1]
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        yield f"http://127.0.0.1:{port}"
    finally:
        server.shutdown()
        server.server_close()


def find_chrome() -> str | None:
    env_chrome = os.environ.get("CHROME_BIN", "").strip()
    if env_chrome:
        return env_chrome if os.path.exists(env_chrome) else shutil.which(env_chrome)
    for candidate in (
        "/usr/bin/google-chrome",
        "/usr/bin/google-chrome-stable",
        "/usr/bin/chromium",
        "/usr/bin/chromium-browser",
    ):
        if os.path.exists(candidate):
            return candidate
    return None


def verify_static_sources() -> None:
    onload_re = re.compile(r'\bonload\s*=\s*["\'][^"\']*renderMathInElement', re.I)
    manifest = json.loads((ROOT / "topics.json").read_text(encoding="utf-8"))
    for topic in manifest["topics"]:
        path = ROOT / "topics" / topic["slug"] / "index.html"
        html = path.read_text(encoding="utf-8")
        assert not onload_re.search(html), f"Inline onload renderMathInElement found in {path}"

    scaffold = (ROOT / "pipeline" / "scaffold.js").read_text(encoding="utf-8")
    assert not onload_re.search(scaffold), "Inline onload renderMathInElement found in pipeline/scaffold.js"
    print("  PASS: Static check (0 inline onload renderMathInElement handlers in 10 topics + scaffold.js)")


def verify_topic_pages(browser, base_url: str) -> None:
    manifest = json.loads((ROOT / "topics.json").read_text(encoding="utf-8"))
    for topic in manifest["topics"]:
        slug = topic["slug"]
        context = browser.new_context(viewport={"width": 1280, "height": 900})
        page = context.new_page()
        page.add_init_script(INSTRUMENT_INIT_SCRIPT)
        errors: list[str] = []
        page.on("pageerror", lambda err: errors.append(str(err)))

        page.goto(f"{base_url}/topics/{slug}/index.html", wait_until="load")
        result = page.evaluate(
            "() => ({ calls: window.__katexCalls, katex: document.querySelectorAll('.katex').length })"
        )
        context.close()

        assert not errors, f"[{slug}] Uncaught page errors: {errors}"

        calls = result["calls"]
        katex_count = result["katex"]
        expected = EXPECTED_KATEX_COUNTS[slug]
        assert katex_count == expected, f"[{slug}] Expected {expected} .katex elements, got {katex_count}"

        if slug == "os-fundamentals":
            assert len(calls) == 0, f"[{slug}] Expected 0 renderMathInElement calls, got {calls}"
        else:
            assert len(calls) >= 1, f"[{slug}] Expected >= 1 renderMathInElement call, got 0"
            for call in calls:
                assert call["tag"] != "BODY", f"[{slug}] Unexpected full-BODY KaTeX walk: {call}"
                assert call["isMain"] or call["isHero"], f"[{slug}] Unexpected KaTeX target: {call}"
                assert not call["isDuplicateTarget"], f"[{slug}] Duplicate KaTeX pass on same container: {call}"

        print(f"  PASS: {slug:24s} katex={katex_count:3d} calls={len(calls)} details={calls}")


def verify_core_variants_synthetic(browser, base_url: str) -> None:
    for variant in ("shared/v1/core.js", "shared/v2/core.js"):
        # Case 1: Scoped main + .hero (chrome ignored, $-free container skipped)
        page = browser.new_page()
        page.set_content(
            f"""<!doctype html><html><head><base href="{base_url}/"></head><body>
            <nav class="a2z-hub-nav">$chrome_ignored$</nav>
            <header class="masthead"><div class="hero">No math here</div></header>
            <main><p>Inline math $x^2$</p></main>
            <footer class="site-foot">$footer_ignored$</footer>
            <script>
              window.__calls = [];
              window.renderMathInElement = function(el, opts) {{
                window.__calls.push({{ tag: el.tagName, cls: el.className, delimiters: opts.delimiters.length, throwOnError: opts.throwOnError }});
              }};
            </script>
            <script src="{base_url}/{variant}"></script>
            <script>OS.boot();</script>
            </body></html>""",
            wait_until="load",
        )
        calls = page.evaluate("() => window.__calls")
        page.close()
        assert len(calls) == 1 and calls[0]["tag"] == "MAIN", f"[{variant}] Scoped check failed: {calls}"
        assert calls[0]["delimiters"] == 2 and calls[0]["throwOnError"] is False

        # Case 2: Fallback to document.body + load-listener single-run guard
        page = browser.new_page()
        page.set_content(
            f"""<!doctype html><html><head><base href="{base_url}/"></head><body>
            <div class="plain-content">Fallback math $$E=mc^2$$</div>
            <script src="{base_url}/{variant}"></script>
            <script>
              window.__calls = [];
              OS.boot();
              window.renderMathInElement = function(el) {{
                window.__calls.push(el.tagName);
              }};
              window.dispatchEvent(new Event('load'));
              window.dispatchEvent(new Event('load'));
            </script>
            </body></html>""",
            wait_until="load",
        )
        calls = page.evaluate("() => window.__calls")
        page.close()
        assert calls == ["BODY"], f"[{variant}] Body fallback / single-run guard failed: {calls}"

        print(f"  PASS: {variant} synthetic checks (scoped main/.hero, $-guard, body fallback, once-only load)")


def main() -> int:
    try:
        from playwright.sync_api import sync_playwright
    except ImportError:
        print("FAIL: playwright is not installed.", file=sys.stderr)
        return 1

    print("Running KaTeX single scoped boot pass regression suite...")
    verify_static_sources()

    launch_kwargs: dict[str, object] = {"headless": True, "args": ["--no-sandbox", "--disable-gpu"]}
    chrome = find_chrome()
    if chrome:
        launch_kwargs["executable_path"] = chrome

    with serve_repo() as base_url:
        with sync_playwright() as p:
            browser = p.chromium.launch(**launch_kwargs)
            try:
                verify_topic_pages(browser, base_url)
                verify_core_variants_synthetic(browser, base_url)
            finally:
                browser.close()

    print("PASS: All KaTeX single scoped boot pass checks succeeded.")
    return 0


if __name__ == "__main__":
    sys.exit(main())
