#!/usr/bin/env python3
"""
Playwright regression test for mobile TOC collapse, resize/breakpoint state
preservation, and IntersectionObserver scrollspy across both core variants
(shared/v1/core.js and shared/v2/core.js).
"""

from __future__ import annotations

import functools
import http.server
import pathlib
import sys
import threading
from contextlib import contextmanager

ROOT = pathlib.Path(__file__).resolve().parent.parent

# Representative guides for each core.js variant
VARIANTS = [
    {
        "name": "v1 (system-design)",
        "path": "topics/system-design/index.html",
        "chapter_href": "#raft",
        "desktop_scroll_href": "#sharding",
    },
    {
        "name": "v2 (os-fundamentals)",
        "path": "topics/os-fundamentals/index.html",
        "chapter_href": "#condvars",
        "desktop_scroll_href": "#paging",
    },
]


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


def wait_for_scrollspy_active(page, expected_href: str, timeout_ms: int = 3000) -> None:
    page.wait_for_function(
        """(href) => {
            const active = Array.from(document.querySelectorAll('.toc-list a.active'));
            return active.length === 1 && active[0].getAttribute('href') === href;
        }""",
        arg=expected_href,
        timeout=timeout_ms,
    )


def verify_variant(browser, base_url: str, variant: dict[str, str]) -> None:
    url = f"{base_url}/{variant['path']}"
    label = variant["name"]
    chapter_href = variant["chapter_href"]
    desktop_scroll_href = variant["desktop_scroll_href"]

    # 1. Mobile-first load, resize transitions, user-opened preservation, auto-close, & scrollspy
    context = browser.new_context(viewport={"width": 390, "height": 844})
    page = context.new_page()
    errors: list[str] = []
    page.on("pageerror", lambda err: errors.append(str(err)))

    page.goto(url, wait_until="domcontentloaded")
    page.wait_for_selector(".toc-details > summary .toc-count")

    # Default mobile state: collapsed, compact bar, >= 44px tap target, scrollY == 0
    initial = page.evaluate(
        """() => {
            const toc = document.querySelector('.toc-details');
            const summary = toc.querySelector(':scope > summary');
            const count = summary.querySelector('.toc-count');
            const activePill = document.querySelector('.a2z-hub-link.is-active');
            return {
                open: toc.open,
                tocHeight: toc.getBoundingClientRect().height,
                summaryHeight: summary.getBoundingClientRect().height,
                countText: count ? count.textContent.trim() : '',
                scrollY: window.scrollY,
                pillLeft: activePill ? activePill.getBoundingClientRect().left : -1,
                pillRight: activePill ? activePill.getBoundingClientRect().right : 9999,
            };
        }"""
    )
    assert initial["open"] is False, (
        f"[{label}] Expected collapsed TOC on mobile load, got {initial}"
    )
    assert initial["tocHeight"] < 56, f"[{label}] Collapsed TOC too tall: {initial['tocHeight']}px"
    assert initial["summaryHeight"] >= 44, (
        f"[{label}] Summary tap target too small: {initial['summaryHeight']}px"
    )
    assert "chapter" in initial["countText"], (
        f"[{label}] Missing chapter count label: {initial['countText']!r}"
    )
    assert initial["scrollY"] == 0, (
        f"[{label}] Expected scrollY == 0 on load, got {initial['scrollY']}"
    )
    assert initial["pillLeft"] >= 0 and initial["pillRight"] <= 390, (
        f"[{label}] Active hub pill not centered in mobile viewport: {initial}"
    )

    # Resize mobile (unopened) -> desktop -> mobile: stays collapsed on return to mobile
    page.set_viewport_size({"width": 1280, "height": 800})
    assert page.eval_on_selector(".toc-details", "el => el.open") is True, (
        f"[{label}] Expected TOC open after resizing to desktop"
    )
    page.set_viewport_size({"width": 390, "height": 844})
    assert page.eval_on_selector(".toc-details", "el => el.open") is False, (
        f"[{label}] Expected TOC collapsed after returning to mobile (never opened by user)"
    )

    # User explicitly opens TOC on mobile -> preserve across mobile & desktop resizes
    page.click(".toc-details > summary")
    page.wait_for_function("() => document.querySelector('.toc-details').open === true")

    # Resize within mobile range (390 -> 768)
    page.set_viewport_size({"width": 768, "height": 1024})
    assert page.eval_on_selector(".toc-details", "el => el.open") is True, (
        f"[{label}] Expected user-opened TOC to stay open on mobile->tablet resize"
    )

    # Resize across 980px breakpoint to desktop (768 -> 1280) and back to mobile (1280 -> 390)
    page.set_viewport_size({"width": 1280, "height": 800})
    assert page.eval_on_selector(".toc-details", "el => el.open") is True, (
        f"[{label}] Expected TOC open on desktop"
    )
    page.set_viewport_size({"width": 390, "height": 844})
    assert page.eval_on_selector(".toc-details", "el => el.open") is True, (
        f"[{label}] Expected user-opened mobile TOC state to be preserved "
        "after desktop->mobile resize"
    )

    # User manually closes TOC on mobile -> return to desktop & back to mobile stays collapsed
    page.click(".toc-details > summary")
    page.wait_for_function("() => document.querySelector('.toc-details').open === false")
    page.set_viewport_size({"width": 1280, "height": 800})
    assert page.eval_on_selector(".toc-details", "el => el.open") is True
    page.set_viewport_size({"width": 390, "height": 844})
    assert page.eval_on_selector(".toc-details", "el => el.open") is False, (
        f"[{label}] Expected manually closed TOC to stay collapsed after desktop->mobile resize"
    )

    # Open TOC on mobile, click a chapter link -> auto-closes, scrolls, updates scrollspy,
    # and resets preserved mobile open state across subsequent resizes
    page.click(".toc-details > summary")
    page.wait_for_function("() => document.querySelector('.toc-details').open === true")
    page.click(f'.toc-list a[href="{chapter_href}"]')
    page.wait_for_function("() => document.querySelector('.toc-details').open === false")
    assert page.evaluate("() => window.scrollY") > 0, (
        f"[{label}] Expected page to scroll to {chapter_href}"
    )

    # Verify scrollspy activates the navigated chapter link on mobile
    page.evaluate(
        """(href) => {
            const target = document.querySelector(href);
            if (target) {
                const offset = Math.round(window.innerHeight * 0.2);
                const top = target.getBoundingClientRect().top + window.scrollY - offset;
                window.scrollTo(0, Math.max(0, top));
            }
        }""",
        chapter_href,
    )
    wait_for_scrollspy_active(page, chapter_href)

    # After chapter auto-close, resizing to desktop and back to mobile keeps TOC collapsed
    page.set_viewport_size({"width": 1280, "height": 800})
    assert page.eval_on_selector(".toc-details", "el => el.open") is True
    page.set_viewport_size({"width": 390, "height": 844})
    assert page.eval_on_selector(".toc-details", "el => el.open") is False, (
        f"[{label}] Expected auto-closed TOC to remain collapsed after desktop->mobile resize"
    )

    assert not errors, f"[{label}] Uncaught page errors on mobile test: {errors}"
    context.close()

    # 2. Desktop-first load + scrollspy + desktop->mobile collapse
    desktop_ctx = browser.new_context(viewport={"width": 1280, "height": 800})
    desktop_page = desktop_ctx.new_page()
    desktop_errors: list[str] = []
    desktop_page.on("pageerror", lambda err: desktop_errors.append(str(err)))

    desktop_page.goto(url, wait_until="domcontentloaded")
    desktop_page.wait_for_selector(".toc-details")
    assert desktop_page.eval_on_selector(".toc-details", "el => el.open") is True, (
        f"[{label}] Expected TOC open on desktop load"
    )

    # Scroll to target chapter on desktop and verify scrollspy updates active link
    desktop_page.evaluate(
        """(href) => {
            const target = document.querySelector(href);
            if (target) {
                const offset = Math.round(window.innerHeight * 0.2);
                const top = target.getBoundingClientRect().top + window.scrollY - offset;
                window.scrollTo(0, Math.max(0, top));
            }
        }""",
        desktop_scroll_href,
    )
    wait_for_scrollspy_active(desktop_page, desktop_scroll_href)

    # Resizing desktop -> mobile collapses TOC since user never opened it on mobile
    desktop_page.set_viewport_size({"width": 390, "height": 844})
    assert desktop_page.eval_on_selector(".toc-details", "el => el.open") is False, (
        f"[{label}] Expected desktop-loaded TOC to collapse when resized to mobile"
    )

    assert not desktop_errors, f"[{label}] Uncaught page errors on desktop test: {desktop_errors}"
    desktop_ctx.close()
    print(f"  PASS: {label} (mobile collapse, resize preservation, auto-close, & scrollspy)")


def main() -> int:
    try:
        from playwright.sync_api import sync_playwright
    except ImportError:
        print(
            "FAIL: playwright is not installed (run with python3 that has playwright).",
            file=sys.stderr,
        )
        return 1

    print("Running mobile TOC breakpoint/resize & scrollspy tests across v1 and v2...")
    with serve_repo() as base_url, sync_playwright() as p:
        browser = p.chromium.launch(headless=True)
        try:
            for variant in VARIANTS:
                verify_variant(browser, base_url, variant)
        finally:
            browser.close()

    print(
        "PASS: All mobile TOC breakpoint/resize and scrollspy checks passed for both core variants."
    )
    return 0


if __name__ == "__main__":
    sys.exit(main())
