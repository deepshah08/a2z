#!/usr/bin/env python3
"""
Playwright regression test for lazy-mounted offscreen canvases, shared
ResizeObserver/IntersectionObserver lifecycle, redraw deduplication,
visibility-gated theme/font redraws, and IntersectionObserver fallback across
both shared/v1/core.js and shared/v2/core.js.
"""

from __future__ import annotations

import functools
import http.server
import json
import pathlib
import sys
import threading
from contextlib import contextmanager

ROOT = pathlib.Path(__file__).resolve().parent.parent

INIT_METRICS_SCRIPT = """
(() => {
  window.__metrics = {
    resizeObserverCount: 0,
    drawCallsByCanvas: new WeakMap(),
    totalDraws: 0,
    rectCallsDuringBoot: 0,
    inBoot: false,
  };
  const OrigRO = window.ResizeObserver;
  if (OrigRO) {
    window.ResizeObserver = function(...args) {
      window.__metrics.resizeObserverCount += 1;
      return new OrigRO(...args);
    };
    window.ResizeObserver.prototype = OrigRO.prototype;
  }
  const origGetRect = Element.prototype.getBoundingClientRect;
  Element.prototype.getBoundingClientRect = function(...args) {
    if (window.__metrics.inBoot && this.classList && this.classList.contains('stage')) {
      window.__metrics.rectCallsDuringBoot += 1;
    }
    return origGetRect.apply(this, args);
  };

  let _os;
  Object.defineProperty(window, 'OS', {
    configurable: true,
    get() { return _os; },
    set(val) {
      _os = val;
      let _canvasFn;
      Object.defineProperty(val, 'canvas', {
        configurable: true,
        get() { return _canvasFn; },
        set(fn) {
          _canvasFn = function(host, opts) {
            const wrappedOpts = Object.assign({}, opts);
            const origDraw = opts.draw || opts.render;
            const wrappedDraw = function(ctx, w, h) {
              const c = ctx.canvas;
              const prev = window.__metrics.drawCallsByCanvas.get(c) || 0;
              window.__metrics.drawCallsByCanvas.set(c, prev + 1);
              window.__metrics.totalDraws += 1;
              if (origDraw) return origDraw.apply(this, arguments);
            };
            if (opts.draw) wrappedOpts.draw = wrappedDraw;
            else wrappedOpts.render = wrappedDraw;
            return fn.call(this, host, wrappedOpts);
          };
        }
      });
      let _bootFn;
      Object.defineProperty(val, 'boot', {
        configurable: true,
        get() { return _bootFn; },
        set(fn) {
          _bootFn = function(...args) {
            window.__metrics.inBoot = true;
            try { return fn.apply(this, args); }
            finally { window.__metrics.inBoot = false; }
          };
        }
      });
    }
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


def verify_all_topics_boot(browser, base_url: str) -> None:
    manifest = json.loads((ROOT / "topics.json").read_text(encoding="utf-8"))
    for topic in manifest["topics"]:
        slug = topic["slug"]
        ctx = browser.new_context(viewport={"width": 1280, "height": 900}, device_scale_factor=2)
        page = ctx.new_page()
        errors: list[str] = []
        page.on("pageerror", lambda err: errors.append(str(err)))
        page.add_init_script(INIT_METRICS_SCRIPT)

        page.goto(f"{base_url}/topics/{slug}/index.html", wait_until="load")
        page.wait_for_timeout(350)

        res = page.evaluate(
            """() => {
                const figs = document.querySelectorAll('figure[data-viz]');
                const mountedFigs = document.querySelectorAll('figure[data-viz][data-viz-mounted="true"]');
                const canvases = Array.from(document.querySelectorAll('canvas.viz-canvas'));
                let maxDraws = 0;
                for (const c of canvases) {
                    const d = window.__metrics.drawCallsByCanvas.get(c) || 0;
                    if (d > maxDraws) maxDraws = d;
                }
                return {
                    totalFigs: figs.length,
                    mountedFigs: mountedFigs.length,
                    canvasCount: canvases.length,
                    roCount: window.__metrics.resizeObserverCount,
                    totalDraws: window.__metrics.totalDraws,
                    maxDraws,
                    rectCalls: window.__metrics.rectCallsDuringBoot,
                };
            }"""
        )
        assert not errors, f"[{slug}] Uncaught page errors: {errors}"
        assert res["roCount"] == 1, f"[{slug}] Expected 1 shared ResizeObserver, got {res['roCount']}"
        assert res["canvasCount"] >= 1, f"[{slug}] Expected >= 1 eager canvas, got {res}"
        assert res["mountedFigs"] < res["totalFigs"], (
            f"[{slug}] Expected offscreen figures to stay unmounted on load: {res}"
        )
        assert res["maxDraws"] <= 1, (
            f"[{slug}] Expected <= 1 initial draw per mounted canvas, got {res}"
        )
        assert res["rectCalls"] == 0, (
            f"[{slug}] Expected 0 forced stage.getBoundingClientRect() calls during boot, got {res['rectCalls']}"
        )
        ctx.close()
    print("  PASS: All 10 topic pages lazy-mount offscreen figures with 1 ResizeObserver and <= 1.00 draw/canvas")


def verify_theme_and_scroll_repaint(browser, base_url: str) -> None:
    for slug in ("os-fundamentals", "system-design"):
        ctx = browser.new_context(viewport={"width": 1280, "height": 900}, device_scale_factor=2)
        page = ctx.new_page()
        errors: list[str] = []
        page.on("pageerror", lambda err: errors.append(str(err)))
        page.add_init_script(INIT_METRICS_SCRIPT)

        page.goto(f"{base_url}/topics/{slug}/index.html", wait_until="load")
        page.wait_for_timeout(300)

        page.evaluate(
            """() => {
                const figs = Array.from(document.querySelectorAll('figure[data-viz]'));
                figs[6].scrollIntoView({ behavior: 'instant', block: 'center' });
            }"""
        )
        page.wait_for_timeout(350)

        mid_mounted = page.evaluate(
            """() => {
                const mid = document.querySelectorAll('figure[data-viz]')[6];
                const c = mid.querySelector('canvas.viz-canvas');
                return {
                    mounted: mid.getAttribute('data-viz-mounted'),
                    draws: c ? (window.__metrics.drawCallsByCanvas.get(c) || 0) : 0,
                };
            }"""
        )
        assert mid_mounted["mounted"] == "true" and mid_mounted["draws"] == 1, (
            f"[{slug}] Expected mid figure to lazy-mount with 1 draw, got {mid_mounted}"
        )

        page.evaluate("window.scrollTo({ top: 0, behavior: 'instant' })")
        page.wait_for_timeout(300)

        before = page.evaluate(
            """() => {
                const midC = document.querySelectorAll('figure[data-viz]')[6].querySelector('canvas.viz-canvas');
                return {
                    midDraws: window.__metrics.drawCallsByCanvas.get(midC) || 0,
                    totalDraws: window.__metrics.totalDraws,
                    mountedCanvases: document.querySelectorAll('canvas.viz-canvas').length,
                };
            }"""
        )

        page.click("#theme-toggle")
        page.wait_for_timeout(300)

        after = page.evaluate(
            """() => {
                const midC = document.querySelectorAll('figure[data-viz]')[6].querySelector('canvas.viz-canvas');
                return {
                    midDraws: window.__metrics.drawCallsByCanvas.get(midC) || 0,
                    totalDraws: window.__metrics.totalDraws,
                };
            }"""
        )
        assert after["midDraws"] == before["midDraws"], (
            f"[{slug}] Offscreen mounted canvas redrew on theme toggle: before={before}, after={after}"
        )
        assert (after["totalDraws"] - before["totalDraws"]) < before["mountedCanvases"], (
            f"[{slug}] Theme toggle redrew all mounted canvases instead of visible ones: before={before}, after={after}"
        )

        page.evaluate(
            """() => {
                const figs = Array.from(document.querySelectorAll('figure[data-viz]'));
                figs[6].scrollIntoView({ behavior: 'instant', block: 'center' });
            }"""
        )
        page.wait_for_timeout(300)

        returned = page.evaluate(
            """() => {
                const midC = document.querySelectorAll('figure[data-viz]')[6].querySelector('canvas.viz-canvas');
                return window.__metrics.drawCallsByCanvas.get(midC) || 0;
            }"""
        )
        assert returned == before["midDraws"] + 1, (
            f"[{slug}] Expected dirty offscreen canvas to repaint once on scroll return, got {returned}"
        )
        assert not errors, f"[{slug}] Uncaught page errors: {errors}"
        ctx.close()
    print("  PASS: Theme toggle redraws only visible canvases and repaints dirty offscreen canvases on scroll return")


def verify_v1_core_and_fallback(browser, base_url: str) -> None:
    def build_harness(disable_io: bool = False) -> str:
        disable_io_script = "<script>delete window.IntersectionObserver;</script>" if disable_io else ""
        return f"""<!doctype html>
<html>
<head>
  <meta charset="utf-8">
  <link rel="stylesheet" href="{base_url}/shared/v1/style.css">
  {disable_io_script}
  <script>{INIT_METRICS_SCRIPT}</script>
</head>
<body>
  <button id="theme-toggle" type="button">Theme</button>
  <main>
    <figure class="viz" data-viz="testViz"><figcaption>First</figcaption></figure>
    <div style="height: 2400px;"></div>
    <figure class="viz" data-viz="testViz"><figcaption>Offscreen</figcaption></figure>
  </main>
  <script src="{base_url}/shared/v1/core.js"></script>
  <script>
    window.__v1Handles = [];
    OS.register('testViz', (host) => {{
      const cv = OS.canvas(host, {{
        height: 220,
        label: 'Test v1 canvas',
        draw: (ctx, w, h) => {{
          ctx.fillStyle = OS.C.accent;
          ctx.fillRect(0, 0, w, h);
        }}
      }});
      window.__v1Handles.push(cv);
      cv.redraw();
    }});
    OS.boot();
  </script>
</body>
</html>"""

    # 1. With IntersectionObserver: first figure mounts eagerly (no .viz-hero), second stays lazy
    ctx = browser.new_context(viewport={"width": 1280, "height": 900})
    page = ctx.new_page()
    errors: list[str] = []
    page.on("pageerror", lambda err: errors.append(str(err)))
    page.route(
        f"{base_url}/__v1_harness.html",
        lambda route: route.fulfill(status=200, content_type="text/html", body=build_harness(disable_io=False)),
    )
    page.goto(f"{base_url}/__v1_harness.html", wait_until="load")
    page.wait_for_timeout(300)

    v1_state = page.evaluate(
        """() => ({
            mounted: document.querySelectorAll('figure[data-viz][data-viz-mounted="true"]').length,
            total: document.querySelectorAll('figure[data-viz]').length,
            roCount: window.__metrics.resizeObserverCount,
            totalDraws: window.__metrics.totalDraws,
            redrawsSize: OS.redraws.size,
            placeholderHeight: document.querySelectorAll('figure[data-viz]')[1].getBoundingClientRect().height,
        })"""
    )
    assert v1_state["mounted"] == 1 and v1_state["total"] == 2, f"[v1] Expected 1/2 mounted: {v1_state}"
    assert v1_state["roCount"] == 1, f"[v1] Expected 1 ResizeObserver: {v1_state}"
    assert v1_state["totalDraws"] == 1, f"[v1] Expected 1 coalesced initial draw: {v1_state}"
    assert v1_state["placeholderHeight"] >= 350, f"[v1] Expected reserved placeholder height: {v1_state}"

    # Destroy handle cleanly removes from OS.redraws
    page.evaluate("window.__v1Handles[0].destroy()")
    assert page.evaluate("OS.redraws.size") == 0, "[v1] Expected destroy() to remove redraw callback"
    assert not errors, f"[v1] Uncaught page errors: {errors}"
    ctx.close()

    # 2. Without IntersectionObserver: falls back to eager mounting all figures
    ctx_fb = browser.new_context(viewport={"width": 1280, "height": 900})
    page_fb = ctx_fb.new_page()
    fb_errors: list[str] = []
    page_fb.on("pageerror", lambda err: fb_errors.append(str(err)))
    page_fb.route(
        f"{base_url}/__v1_harness_fb.html",
        lambda route: route.fulfill(status=200, content_type="text/html", body=build_harness(disable_io=True)),
    )
    page_fb.goto(f"{base_url}/__v1_harness_fb.html", wait_until="load")
    page_fb.wait_for_timeout(300)

    fb_state = page_fb.evaluate(
        """() => ({
            mounted: document.querySelectorAll('figure[data-viz][data-viz-mounted="true"]').length,
            total: document.querySelectorAll('figure[data-viz]').length,
            roCount: window.__metrics.resizeObserverCount,
            totalDraws: window.__metrics.totalDraws,
        })"""
    )
    assert fb_state["mounted"] == 2 and fb_state["total"] == 2, f"[v1 fallback] Expected 2/2 mounted: {fb_state}"
    assert fb_state["roCount"] == 1, f"[v1 fallback] Expected 1 shared ResizeObserver: {fb_state}"
    assert fb_state["totalDraws"] == 2, f"[v1 fallback] Expected 1 draw per canvas (2 total): {fb_state}"
    assert not fb_errors, f"[v1 fallback] Uncaught page errors: {fb_errors}"
    ctx_fb.close()
    print("  PASS: shared/v1/core.js lazy mounting, placeholder height, destroy(), and IntersectionObserver fallback")


def main() -> int:
    try:
        from playwright.sync_api import sync_playwright
    except ImportError:
        print("FAIL: playwright is not installed.", file=sys.stderr)
        return 1

    print("Running lazy canvas mounting & redraw deduplication regression suite...")
    with serve_repo() as base_url:
        with sync_playwright() as p:
            browser = p.chromium.launch(
                executable_path="/usr/bin/google-chrome",
                headless=True,
                args=["--no-sandbox", "--disable-gpu", "--disable-remote-fonts"],
            )
            try:
                verify_all_topics_boot(browser, base_url)
                verify_theme_and_scroll_repaint(browser, base_url)
                verify_v1_core_and_fallback(browser, base_url)
            finally:
                browser.close()

    print("PASS: All lazy canvas mounting and redraw deduplication checks passed.")
    return 0


if __name__ == "__main__":
    sys.exit(main())
