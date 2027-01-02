#!/usr/bin/env python3
"""
Playwright regression test for:
1. A2Z hub grid reflow at 320x256 and 390x844 (0px horizontal overflow) while
   preserving desktop multi-column layout at 1280x800.
2. Dynamic keyboard focusability (tabindex="0", role="region", aria-label) for
   overflowing .table-wrap and .katex-display containers across all 10 topic
   guides, with clean removal on non-overflowing desktop viewports.
3. Keyboard Tab focus, :focus-visible outline, and ArrowRight/ArrowLeft scrolling.
4. Dynamic resize (1280 -> 320 -> 1280), late-inserted KaTeX MutationObserver,
   author-supplied attribute preservation, and shared/v1/core.js parity.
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


def wait_for_scrollable_sync(page) -> None:
    page.wait_for_function(
        """() => {
            if (document.readyState !== 'complete') return false;
            return true;
        }""",
        timeout=15000,
    )
    page.evaluate(
        """async () => {
            if (document.fonts && document.fonts.ready) {
                await document.fonts.ready;
            }
            await new Promise((r) => requestAnimationFrame(() => requestAnimationFrame(r)));
        }"""
    )


def verify_hub_reflow(browser, base_url: str) -> None:
    index_html = (ROOT / "index.html").read_text(encoding="utf-8")
    assert "minmax(min(100%, 310px), 1fr)" in index_html, (
        "Expected index.html to contain minmax(min(100%, 310px), 1fr)"
    )

    for width, height in [(320, 256), (390, 844)]:
        ctx = browser.new_context(viewport={"width": width, "height": height})
        page = ctx.new_page()
        errors: list[str] = []
        page.on("pageerror", lambda err: errors.append(str(err)))
        page.goto(f"{base_url}/index.html", wait_until="load")
        wait_for_scrollable_sync(page)

        metrics = page.evaluate(
            """() => ({
                scrollWidth: document.documentElement.scrollWidth,
                clientWidth: document.documentElement.clientWidth,
                bodyScrollWidth: document.body.scrollWidth,
                cardCount: document.querySelectorAll('.topic-card').length,
            })"""
        )
        assert metrics["scrollWidth"] == metrics["clientWidth"], (
            f"[hub {width}x{height}] Horizontal overflow detected: {metrics}"
        )
        assert metrics["cardCount"] == 10, f"[hub {width}x{height}] Expected 10 topic cards: {metrics}"
        assert not errors, f"[hub {width}x{height}] Uncaught errors: {errors}"
        ctx.close()

    # Desktop multi-column preservation check
    ctx = browser.new_context(viewport={"width": 1280, "height": 800})
    page = ctx.new_page()
    page.goto(f"{base_url}/index.html", wait_until="load")
    wait_for_scrollable_sync(page)
    cols = page.evaluate(
        """() => {
            const cards = Array.from(document.querySelectorAll('.topic-card'));
            const firstRowTop = Math.round(cards[0].getBoundingClientRect().top);
            return cards.filter(c => Math.abs(Math.round(c.getBoundingClientRect().top) - firstRowTop) <= 2).length;
        }"""
    )
    assert cols >= 3, f"[hub 1280x800] Expected >= 3 columns on desktop, got {cols}"
    ctx.close()
    print("PASS: Hub reflow (320x256, 390x844) and desktop multi-column grid (1280x800)")


def verify_all_topics_scrollable_regions(browser, base_url: str, slugs: list[str]) -> tuple[str, int]:
    total_overflowing_320 = 0
    total_overflowing_390 = 0
    equation_slug: str | None = None

    for width, height in [(320, 256), (390, 844)]:
        ctx = browser.new_context(viewport={"width": width, "height": height})
        for slug in slugs:
            page = ctx.new_page()
            errors: list[str] = []
            page.on("pageerror", lambda err: errors.append(str(err)))
            page.goto(f"{base_url}/topics/{slug}/index.html", wait_until="load")
            wait_for_scrollable_sync(page)

            audit = page.evaluate(
                """() => {
                    const els = Array.from(document.querySelectorAll('.table-wrap, .katex-display'));
                    const overflowing = [];
                    const bad = [];
                    for (const el of els) {
                        const isOver = el.scrollWidth > el.clientWidth + 1;
                        if (isOver) {
                            const info = {
                                cls: el.className,
                                scrollWidth: el.scrollWidth,
                                clientWidth: el.clientWidth,
                                tabindex: el.getAttribute('tabindex'),
                                role: el.getAttribute('role'),
                                ariaLabel: el.getAttribute('aria-label'),
                                managed: el.getAttribute('data-scroll-focus-managed'),
                            };
                            overflowing.push(info);
                            if (info.tabindex !== '0' || info.role !== 'region' || !info.ariaLabel || !info.ariaLabel.trim()) {
                                bad.push(info);
                            }
                        }
                    }
                    return { total: els.length, overflowing, bad };
                }"""
            )
            assert not errors, f"[{slug} {width}x{height}] Uncaught errors: {errors}"
            assert not audit["bad"], (
                f"[{slug} {width}x{height}] Overflowing scrollable region(s) missing a11y attributes: {audit['bad']}"
            )
            if width == 320:
                total_overflowing_320 += len(audit["overflowing"])
                if equation_slug is None and any("katex-display" in o["cls"] for o in audit["overflowing"]):
                    equation_slug = slug
            else:
                total_overflowing_390 += len(audit["overflowing"])
            page.close()
        ctx.close()

    assert total_overflowing_320 > 0, "Expected at least 1 overflowing scrollable region across topics at 320x256"
    assert total_overflowing_390 > 0, "Expected at least 1 overflowing scrollable region across topics at 390x844"
    print(
        f"PASS: All {len(slugs)} topic guides verified — "
        f"{total_overflowing_320} overflowing regions at 320x256, "
        f"{total_overflowing_390} at 390x844, all focusable with role='region' & aria-label"
    )
    return equation_slug or "", total_overflowing_320


def verify_desktop_clean_tab_order(browser, base_url: str, slugs: list[str]) -> None:
    ctx = browser.new_context(viewport={"width": 1280, "height": 800})
    checked_non_overflowing = 0
    for slug in slugs:
        page = ctx.new_page()
        errors: list[str] = []
        page.on("pageerror", lambda err: errors.append(str(err)))
        page.goto(f"{base_url}/topics/{slug}/index.html", wait_until="load")
        wait_for_scrollable_sync(page)

        result = page.evaluate(
            """() => {
                const els = Array.from(document.querySelectorAll('.table-wrap, .katex-display'));
                let nonOverflowing = 0;
                const stray = [];
                for (const el of els) {
                    if (el.scrollWidth <= el.clientWidth + 1) {
                        nonOverflowing += 1;
                        if (el.getAttribute('tabindex') === '0' || el.getAttribute('data-scroll-focus-managed') === 'true') {
                            stray.push({
                                cls: el.className,
                                tabindex: el.getAttribute('tabindex'),
                                role: el.getAttribute('role'),
                                managed: el.getAttribute('data-scroll-focus-managed'),
                            });
                        }
                    }
                }
                return { nonOverflowing, stray };
            }"""
        )
        assert not errors, f"[{slug} 1280x800] Uncaught errors: {errors}"
        assert not result["stray"], (
            f"[{slug} 1280x800] Non-overflowing region(s) should not be in tab order: {result['stray']}"
        )
        checked_non_overflowing += result["nonOverflowing"]
        page.close()
    ctx.close()
    assert checked_non_overflowing > 0, "Expected non-overflowing .table-wrap/.katex-display regions on desktop"
    print(f"PASS: Desktop 1280x800 clean tab order ({checked_non_overflowing} non-overflowing regions excluded)")


def verify_keyboard_scroll_and_focus_ring(browser, base_url: str, equation_slug: str) -> None:
    # 1. Test .table-wrap keyboard Tab focus, focus ring, and ArrowRight/ArrowLeft scrolling
    ctx = browser.new_context(viewport={"width": 320, "height": 568})
    page = ctx.new_page()
    errors: list[str] = []
    page.on("pageerror", lambda err: errors.append(str(err)))
    page.goto(f"{base_url}/topics/os-fundamentals/index.html", wait_until="load")
    wait_for_scrollable_sync(page)

    # Insert a temporary focusable anchor immediately before .table-wrap so Tab lands directly on .table-wrap
    page.evaluate(
        """() => {
            const tw = document.querySelector('.table-wrap');
            tw.scrollIntoView({ block: 'center' });
            const probe = document.createElement('button');
            probe.id = 'kb-probe';
            probe.textContent = 'Probe';
            tw.parentNode.insertBefore(probe, tw);
            probe.focus();
        }"""
    )
    page.keyboard.press("Tab")
    focused_table = page.evaluate(
        """() => {
            const active = document.activeElement;
            const cs = getComputedStyle(active);
            return {
                isTableWrap: active.classList.contains('table-wrap'),
                focusVisible: active.matches(':focus-visible'),
                outlineStyle: cs.outlineStyle,
                outlineWidth: cs.outlineWidth,
                scrollLeft: active.scrollLeft,
                scrollWidth: active.scrollWidth,
                clientWidth: active.clientWidth,
            };
        }"""
    )
    assert focused_table["isTableWrap"], f"Expected Tab to focus .table-wrap, got {focused_table}"
    assert focused_table["focusVisible"], f"Expected :focus-visible on .table-wrap, got {focused_table}"
    assert focused_table["outlineStyle"] != "none" and focused_table["outlineWidth"] != "0px", (
        f"Expected visible outline on .table-wrap, got {focused_table}"
    )

    page.keyboard.press("ArrowRight")
    page.keyboard.press("ArrowRight")
    page.wait_for_function("() => document.querySelector('.table-wrap').scrollLeft > 0", timeout=3000)
    scrolled_right = page.eval_on_selector(".table-wrap", "el => el.scrollLeft")
    assert scrolled_right > 0, f"Expected ArrowRight to scroll .table-wrap, got scrollLeft={scrolled_right}"

    page.keyboard.press("ArrowLeft")
    page.keyboard.press("ArrowLeft")
    page.wait_for_function(
        "(prev) => document.querySelector('.table-wrap').scrollLeft < prev",
        arg=scrolled_right,
        timeout=3000,
    )
    assert not errors, f"Uncaught errors during table keyboard test: {errors}"
    ctx.close()

    # 2. Test .katex-display keyboard Tab focus, focus ring, and ArrowRight scrolling
    if equation_slug:
        ctx = browser.new_context(viewport={"width": 320, "height": 568})
        page = ctx.new_page()
        eq_errors: list[str] = []
        page.on("pageerror", lambda err: eq_errors.append(str(err)))
        page.goto(f"{base_url}/topics/{equation_slug}/index.html", wait_until="load")
        wait_for_scrollable_sync(page)

        page.evaluate(
            """() => {
                const eq = Array.from(document.querySelectorAll('.katex-display'))
                    .find(el => el.scrollWidth > el.clientWidth + 1);
                if (!eq) throw new Error('No overflowing .katex-display found');
                eq.dataset.testTarget = 'true';
                eq.scrollIntoView({ block: 'center' });
                const probe = document.createElement('button');
                probe.id = 'kb-probe-eq';
                probe.textContent = 'Probe';
                eq.parentNode.insertBefore(probe, eq);
                probe.focus();
            }"""
        )
        page.keyboard.press("Tab")
        focused_eq = page.evaluate(
            """() => {
                const active = document.activeElement;
                const cs = getComputedStyle(active);
                return {
                    isTarget: active.dataset && active.dataset.testTarget === 'true',
                    focusVisible: active.matches(':focus-visible'),
                    outlineStyle: cs.outlineStyle,
                    outlineWidth: cs.outlineWidth,
                };
            }"""
        )
        assert focused_eq["isTarget"], f"Expected Tab to focus overflowing .katex-display, got {focused_eq}"
        assert focused_eq["focusVisible"], f"Expected :focus-visible on .katex-display, got {focused_eq}"
        assert focused_eq["outlineStyle"] != "none" and focused_eq["outlineWidth"] != "0px", (
            f"Expected visible outline on .katex-display, got {focused_eq}"
        )

        page.keyboard.press("ArrowRight")
        page.keyboard.press("ArrowRight")
        page.wait_for_function(
            "() => document.querySelector('.katex-display[data-test-target=\"true\"]').scrollLeft > 0",
            timeout=3000,
        )
        assert not eq_errors, f"Uncaught errors during equation keyboard test: {eq_errors}"
        ctx.close()

    print("PASS: Keyboard Tab focus, :focus-visible outline, and ArrowRight/ArrowLeft scrolling")


def verify_dynamic_resize_and_v1_parity(browser, base_url: str) -> None:
    # 1. Dynamic resize on os-fundamentals (1280 -> 320 -> 1280)
    ctx = browser.new_context(viewport={"width": 1280, "height": 800})
    page = ctx.new_page()
    errors: list[str] = []
    console_errors: list[str] = []
    page.on("pageerror", lambda err: errors.append(str(err)))
    page.on("console", lambda msg: console_errors.append(msg.text) if msg.type == "error" else None)

    page.goto(f"{base_url}/topics/os-fundamentals/index.html", wait_until="load")
    wait_for_scrollable_sync(page)

    assert page.eval_on_selector(".table-wrap", "el => el.getAttribute('tabindex')") is None
    assert page.eval_on_selector(".table-wrap", "el => el.getAttribute('role')") is None

    page.set_viewport_size({"width": 320, "height": 256})
    page.wait_for_function(
        """() => {
            const el = document.querySelector('.table-wrap');
            return el.getAttribute('tabindex') === '0'
                && el.getAttribute('role') === 'region'
                && Boolean(el.getAttribute('aria-label'))
                && el.getAttribute('data-scroll-focus-managed') === 'true';
        }""",
        timeout=3000,
    )

    page.set_viewport_size({"width": 1280, "height": 800})
    page.wait_for_function(
        """() => {
            const el = document.querySelector('.table-wrap');
            return el.getAttribute('tabindex') === null
                && el.getAttribute('role') === null
                && el.getAttribute('aria-label') === null
                && el.getAttribute('data-scroll-focus-managed') === null;
        }""",
        timeout=3000,
    )
    assert not errors, f"Uncaught page errors during resize test: {errors}"
    filtered_console = [e for e in console_errors if "favicon.ico" not in e]
    assert not filtered_console, f"Console errors during resize test: {filtered_console}"
    ctx.close()

    # 2. shared/v1/core.js parity, author-supplied attribute preservation, <caption> label, late MutationObserver
    ctx = browser.new_context(viewport={"width": 320, "height": 480})
    page = ctx.new_page()
    v1_errors: list[str] = []
    page.on("pageerror", lambda err: v1_errors.append(str(err)))
    page.goto(f"{base_url}/index.html", wait_until="domcontentloaded")
    page.set_content(
        f"""<!doctype html>
        <html lang="en">
        <head>
          <link rel="stylesheet" href="{base_url}/shared/v1/style.css">
          <link rel="stylesheet" href="{base_url}/shared/focus.css">
        </head>
        <body style="margin:0;padding:10px;">
          <section id="sec1">
            <h2>Benchmarks</h2>
            <div id="custom-wrap" class="table-wrap" role="group" aria-label="Author custom label">
              <div style="width:700px;height:20px;">Wide custom content</div>
            </div>
            <div id="caption-wrap" class="table-wrap">
              <table><caption>Latency Comparison</caption><tr><td style="min-width:700px;">Wide</td></tr></table>
            </div>
            <div id="late-host"></div>
          </section>
          <script src="{base_url}/shared/v1/core.js"></script>
        </body>
        </html>""",
        wait_until="load",
    )
    page.evaluate("() => OS.boot()")
    page.wait_for_function(
        "() => document.getElementById('caption-wrap').getAttribute('tabindex') === '0'",
        timeout=3000,
    )

    state_narrow = page.evaluate(
        """() => {
            const custom = document.getElementById('custom-wrap');
            const cap = document.getElementById('caption-wrap');
            return {
                customTab: custom.getAttribute('tabindex'),
                customRole: custom.getAttribute('role'),
                customLabel: custom.getAttribute('aria-label'),
                capTab: cap.getAttribute('tabindex'),
                capRole: cap.getAttribute('role'),
                capLabel: cap.getAttribute('aria-label'),
            };
        }"""
    )
    assert state_narrow["customTab"] == "0", f"[v1] Expected tabindex='0' on custom-wrap: {state_narrow}"
    assert state_narrow["customRole"] == "group", f"[v1] Author role overwritten: {state_narrow}"
    assert state_narrow["customLabel"] == "Author custom label", f"[v1] Author aria-label overwritten: {state_narrow}"
    assert state_narrow["capTab"] == "0", f"[v1] Expected tabindex='0' on caption-wrap: {state_narrow}"
    assert state_narrow["capRole"] == "region", f"[v1] Expected role='region' on caption-wrap: {state_narrow}"
    assert state_narrow["capLabel"] == "Latency Comparison", f"[v1] Expected caption label: {state_narrow}"

    # Late-inserted .katex-display observed by MutationObserver
    page.evaluate(
        """() => {
            const eq = document.createElement('span');
            eq.id = 'late-eq';
            eq.className = 'katex-display';
            eq.style.display = 'block';
            eq.innerHTML = '<span style="display:inline-block;width:700px;">E = mc^2</span>';
            document.getElementById('late-host').appendChild(eq);
        }"""
    )
    page.wait_for_function(
        "() => document.getElementById('late-eq').getAttribute('tabindex') === '0'",
        timeout=3000,
    )
    late_label = page.eval_on_selector("#late-eq", "el => el.getAttribute('aria-label')")
    assert "Benchmarks" in (late_label or ""), f"[v1] Expected heading in late equation label, got {late_label!r}"

    # Resize wide -> helper-managed attributes removed, author-supplied attributes preserved
    page.set_viewport_size({"width": 1280, "height": 800})
    page.wait_for_function(
        "() => document.getElementById('custom-wrap').getAttribute('tabindex') === null",
        timeout=3000,
    )
    state_wide = page.evaluate(
        """() => {
            const custom = document.getElementById('custom-wrap');
            const cap = document.getElementById('caption-wrap');
            const eq = document.getElementById('late-eq');
            return {
                customTab: custom.getAttribute('tabindex'),
                customRole: custom.getAttribute('role'),
                customLabel: custom.getAttribute('aria-label'),
                capTab: cap.getAttribute('tabindex'),
                capRole: cap.getAttribute('role'),
                capLabel: cap.getAttribute('aria-label'),
                eqTab: eq.getAttribute('tabindex'),
            };
        }"""
    )
    assert state_wide["customTab"] is None
    assert state_wide["customRole"] == "group", f"[v1] Author role removed on resize: {state_wide}"
    assert state_wide["customLabel"] == "Author custom label", f"[v1] Author aria-label removed on resize: {state_wide}"
    assert state_wide["capTab"] is None and state_wide["capRole"] is None and state_wide["capLabel"] is None
    assert state_wide["eqTab"] is None
    assert not v1_errors, f"[v1] Uncaught errors: {v1_errors}"
    ctx.close()
    print("PASS: Dynamic resize (1280 -> 320 -> 1280), author-attribute preservation, and shared/v1/core.js parity")


def verify_negative_tabindex_and_attribute_cleanup(browser, base_url: str) -> None:
    """Focused regression tests across shared/v1/core.js and shared/v2/core.js for:
    - Upgrading negative tabindex (-1, -2) to '0' when overflowing and restoring on cleanup
    - Keyboard Tab reachability of an upgraded tabindex='-1' scrollable region
    - Idempotent re-sync while overflowing (preserving saved original tabindex)
    - Leaving non-overflowing negative tabindex untouched
    - Preserving author-defined tabindex='0', role, aria-label, and aria-labelledby
    - Repeated resize cycles (320 -> 1280 -> 320 -> 1280) and dynamic content width changes
    - Removing all data-scroll-focus-* tracking attributes on cleanup
    """
    for version in ("v1", "v2"):
        ctx = browser.new_context(viewport={"width": 320, "height": 640})
        page = ctx.new_page()
        errors: list[str] = []
        page.on("pageerror", lambda err: errors.append(str(err)))
        page.goto(f"{base_url}/index.html", wait_until="domcontentloaded")
        page.set_content(
            f"""<!doctype html>
            <html lang="en">
            <head>
              <link rel="stylesheet" href="{base_url}/shared/{version}/style.css">
              <link rel="stylesheet" href="{base_url}/shared/focus.css">
            </head>
            <body style="margin:0;padding:10px;">
              <section id="sec-neg">
                <h2 id="bench-heading">Memory Hierarchy</h2>
                <button id="tab-probe" type="button">Probe</button>
                <div id="neg-table" class="table-wrap" tabindex="-1">
                  <div style="width:700px;height:20px;">Wide table with tabindex=-1</div>
                </div>
                <div id="neg-custom" class="table-wrap" tabindex="-1" role="group" aria-label="Custom neg table">
                  <div style="width:700px;height:20px;">Wide custom table with tabindex=-1</div>
                </div>
                <span id="neg-eq" class="katex-display" tabindex="-2" style="display:block;">
                  <span style="display:inline-block;width:700px;">a + b = c</span>
                </span>
                <div id="neg-fit" class="table-wrap" tabindex="-1">
                  <div style="width:120px;height:20px;">Fits cleanly</div>
                </div>
                <div id="author-zero" class="table-wrap" tabindex="0">
                  <div style="width:700px;height:20px;">Author tabindex=0</div>
                </div>
                <div id="author-labelledby" class="table-wrap" aria-labelledby="bench-heading">
                  <div style="width:700px;height:20px;">Author aria-labelledby</div>
                </div>
                <div id="author-all" class="table-wrap" tabindex="0" role="group" aria-label="All author attrs">
                  <div style="width:700px;height:20px;">All author attributes</div>
                </div>
                <div id="dynamic-content" class="table-wrap" tabindex="-1">
                  <div id="dynamic-inner" style="width:120px;height:20px;">Dynamic width</div>
                </div>
              </section>
              <script src="{base_url}/shared/{version}/core.js"></script>
            </body>
            </html>""",
            wait_until="load",
        )
        page.evaluate("() => OS.boot()")
        page.wait_for_function(
            "() => document.getElementById('neg-table').getAttribute('tabindex') === '0'",
            timeout=3000,
        )

        # Re-run syncScrollableRegions while still overflowing to verify idempotency
        page.evaluate("() => OS.syncScrollableRegions()")

        def snapshot():
            return page.evaluate(
                """() => {
                    const ids = [
                        'neg-table', 'neg-custom', 'neg-eq', 'neg-fit',
                        'author-zero', 'author-labelledby', 'author-all', 'dynamic-content'
                    ];
                    const out = {};
                    for (const id of ids) {
                        const el = document.getElementById(id);
                        out[id] = {
                            tabindex: el.getAttribute('tabindex'),
                            role: el.getAttribute('role'),
                            ariaLabel: el.getAttribute('aria-label'),
                            ariaLabelledby: el.getAttribute('aria-labelledby'),
                            managed: el.getAttribute('data-scroll-focus-managed'),
                            managesTab: el.getAttribute('data-scroll-focus-tabindex'),
                            prevTab: el.getAttribute('data-scroll-focus-prev-tabindex'),
                            managesRole: el.getAttribute('data-scroll-focus-role'),
                            managesLabel: el.getAttribute('data-scroll-focus-label'),
                        };
                    }
                    return out;
                }"""
            )

        narrow = snapshot()
        # 1. Negative tabindex upgraded to '0' and original saved
        assert narrow["neg-table"]["tabindex"] == "0", f"[{version}] neg-table not upgraded: {narrow['neg-table']}"
        assert narrow["neg-table"]["prevTab"] == "-1", f"[{version}] neg-table prev tabindex lost: {narrow['neg-table']}"
        assert narrow["neg-table"]["role"] == "region"
        assert "Memory Hierarchy" in (narrow["neg-table"]["ariaLabel"] or "")
        assert narrow["neg-table"]["managed"] == "true"

        # 2. Keyboard Tab actually lands on the upgraded tabindex='-1' element
        page.evaluate("() => document.getElementById('tab-probe').focus()")
        page.keyboard.press("Tab")
        active_id = page.evaluate("() => document.activeElement && document.activeElement.id")
        assert active_id == "neg-table", f"[{version}] Expected Tab to focus upgraded #neg-table, got {active_id!r}"

        # 3. Negative tabindex with author role/aria-label: upgrades tabindex, preserves author attrs
        assert narrow["neg-custom"]["tabindex"] == "0"
        assert narrow["neg-custom"]["prevTab"] == "-1"
        assert narrow["neg-custom"]["role"] == "group"
        assert narrow["neg-custom"]["ariaLabel"] == "Custom neg table"
        assert narrow["neg-custom"]["managesRole"] is None
        assert narrow["neg-custom"]["managesLabel"] is None

        # 4. Negative tabindex='-2' on .katex-display upgraded and original saved
        assert narrow["neg-eq"]["tabindex"] == "0"
        assert narrow["neg-eq"]["prevTab"] == "-2"
        assert narrow["neg-eq"]["role"] == "region"
        assert "Memory Hierarchy" in (narrow["neg-eq"]["ariaLabel"] or "")

        # 5. Non-overflowing tabindex='-1' left untouched
        assert narrow["neg-fit"]["tabindex"] == "-1"
        assert narrow["neg-fit"]["managed"] is None
        assert narrow["neg-fit"]["prevTab"] is None
        assert narrow["neg-fit"]["role"] is None

        # 6. Author tabindex='0' preserved (not marked managed for tabindex), role/label added
        assert narrow["author-zero"]["tabindex"] == "0"
        assert narrow["author-zero"]["managesTab"] is None
        assert narrow["author-zero"]["prevTab"] is None
        assert narrow["author-zero"]["role"] == "region"
        assert narrow["author-zero"]["ariaLabel"] is not None
        assert narrow["author-zero"]["managed"] == "true"

        # 7. Author aria-labelledby preserved (no aria-label added)
        assert narrow["author-labelledby"]["tabindex"] == "0"
        assert narrow["author-labelledby"]["ariaLabel"] is None
        assert narrow["author-labelledby"]["ariaLabelledby"] == "bench-heading"
        assert narrow["author-labelledby"]["managesLabel"] is None

        # 8. All author attributes present -> nothing managed
        assert narrow["author-all"]["tabindex"] == "0"
        assert narrow["author-all"]["role"] == "group"
        assert narrow["author-all"]["ariaLabel"] == "All author attrs"
        assert narrow["author-all"]["managed"] is None

        # 9. Dynamic content width toggle: grow -> overflow upgrades, shrink -> restores '-1'
        assert narrow["dynamic-content"]["tabindex"] == "-1"
        page.evaluate(
            """() => {
                document.getElementById('dynamic-inner').style.width = '700px';
                OS.syncScrollableRegions();
            }"""
        )
        dyn_over = snapshot()["dynamic-content"]
        assert dyn_over["tabindex"] == "0" and dyn_over["prevTab"] == "-1", f"[{version}] dyn grow failed: {dyn_over}"

        page.evaluate(
            """() => {
                document.getElementById('dynamic-inner').style.width = '120px';
                OS.syncScrollableRegions();
            }"""
        )
        dyn_fit = snapshot()["dynamic-content"]
        assert dyn_fit["tabindex"] == "-1"
        assert dyn_fit["prevTab"] is None
        assert dyn_fit["managed"] is None
        assert dyn_fit["role"] is None
        assert dyn_fit["ariaLabel"] is None

        # 10. Resize wide (320 -> 1280): restore negative tabindex & clean up all helper-managed attrs
        page.set_viewport_size({"width": 1280, "height": 800})
        page.wait_for_function(
            "() => document.getElementById('neg-table').getAttribute('tabindex') === '-1'",
            timeout=3000,
        )
        wide = snapshot()
        for neg_id, expected_tab in [("neg-table", "-1"), ("neg-eq", "-2")]:
            assert wide[neg_id]["tabindex"] == expected_tab, f"[{version}] {neg_id} not restored: {wide[neg_id]}"
            assert wide[neg_id]["role"] is None
            assert wide[neg_id]["ariaLabel"] is None
            assert wide[neg_id]["managed"] is None
            assert wide[neg_id]["managesTab"] is None
            assert wide[neg_id]["prevTab"] is None
            assert wide[neg_id]["managesRole"] is None
            assert wide[neg_id]["managesLabel"] is None

        assert wide["neg-custom"]["tabindex"] == "-1"
        assert wide["neg-custom"]["role"] == "group"
        assert wide["neg-custom"]["ariaLabel"] == "Custom neg table"
        assert wide["neg-custom"]["managed"] is None
        assert wide["neg-custom"]["prevTab"] is None

        assert wide["author-zero"]["tabindex"] == "0"
        assert wide["author-zero"]["role"] is None
        assert wide["author-zero"]["ariaLabel"] is None
        assert wide["author-zero"]["managed"] is None

        assert wide["author-labelledby"]["tabindex"] is None
        assert wide["author-labelledby"]["role"] is None
        assert wide["author-labelledby"]["ariaLabel"] is None
        assert wide["author-labelledby"]["ariaLabelledby"] == "bench-heading"
        assert wide["author-labelledby"]["managed"] is None

        assert wide["author-all"]["tabindex"] == "0"
        assert wide["author-all"]["role"] == "group"
        assert wide["author-all"]["ariaLabel"] == "All author attrs"
        assert wide["author-all"]["managed"] is None

        # 11. Second resize cycle (1280 -> 320 -> 1280) confirms repeatable upgrade and restoration
        page.set_viewport_size({"width": 320, "height": 640})
        page.wait_for_function(
            "() => document.getElementById('neg-table').getAttribute('tabindex') === '0'",
            timeout=3000,
        )
        narrow_again = snapshot()
        assert narrow_again["neg-table"]["prevTab"] == "-1"
        assert narrow_again["neg-eq"]["tabindex"] == "0" and narrow_again["neg-eq"]["prevTab"] == "-2"

        page.set_viewport_size({"width": 1280, "height": 800})
        page.wait_for_function(
            "() => document.getElementById('neg-table').getAttribute('tabindex') === '-1'",
            timeout=3000,
        )
        wide_again = snapshot()
        assert wide_again["neg-table"]["managed"] is None and wide_again["neg-table"]["prevTab"] is None
        assert wide_again["neg-eq"]["tabindex"] == "-2" and wide_again["neg-eq"]["managed"] is None

        assert not errors, f"[{version}] Uncaught errors: {errors}"
        ctx.close()

    print("PASS: Negative tabindex upgrade/restoration, resize cycles, and attribute cleanup (v1 & v2)")


def main() -> int:
    try:
        from playwright.sync_api import sync_playwright
    except ImportError as exc:
        print(f"ERROR: playwright is required to run this test: {exc}", file=sys.stderr)
        return 1

    manifest = json.loads((ROOT / "topics.json").read_text(encoding="utf-8"))
    slugs = [t["slug"] for t in manifest["topics"]]

    with serve_repo() as base_url:
        with sync_playwright() as p:
            browser = p.chromium.launch(
                executable_path="/usr/bin/google-chrome",
                headless=True,
                args=["--no-sandbox", "--disable-gpu"],
            )
            try:
                verify_hub_reflow(browser, base_url)
                equation_slug, _ = verify_all_topics_scrollable_regions(browser, base_url, slugs)
                verify_desktop_clean_tab_order(browser, base_url, slugs)
                verify_keyboard_scroll_and_focus_ring(browser, base_url, equation_slug)
                verify_dynamic_resize_and_v1_parity(browser, base_url)
                verify_negative_tabindex_and_attribute_cleanup(browser, base_url)
            finally:
                browser.close()

    print("ALL HUB REFLOW & SCROLLABLE FOCUS CHECKS PASSED.")
    return 0


if __name__ == "__main__":
    sys.exit(main())
