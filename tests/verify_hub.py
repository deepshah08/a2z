#!/usr/bin/env python3
"""Static integrity check for the unified A2Z Field Guides Hub."""

from __future__ import annotations

from html.parser import HTMLParser
import json
import pathlib
import re
import sys

ROOT = pathlib.Path(__file__).resolve().parent.parent


def is_local_ref(url: str) -> bool:
    if not url or url.startswith(("#", "http://", "https://", "mailto:", "data:", "javascript:")):
        return False
    return True


def is_third_party_url(url: str) -> bool:
    return url.startswith(("http://", "https://", "//"))


def topic_has_latex(html_text: str) -> bool:
    """Return True if the topic body contains LaTeX delimiters outside <script> blocks."""
    body = html_text.split("</head>", 1)[-1] if "</head>" in html_text else html_text
    body_no_scripts = re.sub(r"<script\b[^>]*>.*?</script>", "", body, flags=re.S | re.I)
    return ("$$" in body_no_scripts) or (body_no_scripts.count("$") >= 2)


class _HeadAssetParser(HTMLParser):
    """Collect <link> and <script> tags in <head> along with <noscript> nesting state."""

    def __init__(self) -> None:
        super().__init__(convert_charrefs=True)
        self._in_head = False
        self._noscript_depth = 0
        self.links: list[dict[str, object]] = []
        self.scripts: list[dict[str, object]] = []

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        tag_l = tag.lower()
        if tag_l == "head":
            self._in_head = True
            return
        if not self._in_head:
            return
        if tag_l == "noscript":
            self._noscript_depth += 1
            return
        attr_map = {k.lower(): (v if v is not None else "") for k, v in attrs}
        if tag_l == "link":
            self.links.append(
                {
                    "rel": {tok.lower() for tok in attr_map.get("rel", "").split()},
                    "as": attr_map.get("as", "").strip().lower(),
                    "href": attr_map.get("href", "").strip(),
                    "media": attr_map.get("media", "").strip().lower(),
                    "onload": attr_map.get("onload", "").strip(),
                    "in_noscript": self._noscript_depth > 0,
                }
            )
        elif tag_l == "script":
            self.scripts.append(
                {
                    "src": attr_map.get("src", "").strip(),
                    "defer": "defer" in attr_map,
                    "in_noscript": self._noscript_depth > 0,
                }
            )

    def handle_startendtag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        self.handle_starttag(tag, attrs)
        if tag.lower() == "noscript" and self._noscript_depth > 0:
            self._noscript_depth -= 1

    def handle_endtag(self, tag: str) -> None:
        tag_l = tag.lower()
        if tag_l == "head":
            self._in_head = False
        elif tag_l == "noscript" and self._noscript_depth > 0:
            self._noscript_depth -= 1


def _is_non_blocking_stylesheet(link: dict[str, object]) -> bool:
    rel = link["rel"]
    if link["in_noscript"]:
        return False
    if "preload" in rel and link["as"] == "style" and bool(link["onload"]):
        return True
    if "stylesheet" in rel and link["media"] == "print" and bool(link["onload"]):
        return True
    return False


def audit_head_assets(html_text: str, rel: pathlib.Path, is_topic: bool) -> list[str]:
    """Reject synchronous third-party stylesheets and enforce conditional KaTeX loading."""
    parser = _HeadAssetParser()
    parser.feed(html_text)
    parser.close()

    errors: list[str] = []

    # 1. Reject any synchronous third-party stylesheet outside <noscript>
    for link in parser.links:
        href = str(link["href"])
        rel_tokens = link["rel"]
        if not is_third_party_url(href):
            continue
        if "stylesheet" in rel_tokens and not link["in_noscript"]:
            if not (link["media"] == "print" and bool(link["onload"])):
                errors.append(f"SYNCHRONOUS THIRD-PARTY STYLESHEET in {rel}: {href}")

    # 2. Verify Google Fonts uses non-blocking loading with a <noscript> fallback
    gfont_async = [
        l for l in parser.links
        if "fonts.googleapis.com/css2" in str(l["href"]) and _is_non_blocking_stylesheet(l)
    ]
    gfont_noscript = [
        l for l in parser.links
        if "fonts.googleapis.com/css2" in str(l["href"])
        and l["in_noscript"]
        and "stylesheet" in l["rel"]
    ]
    if not gfont_async:
        errors.append(f"MISSING NON-BLOCKING GOOGLE FONTS LINK in {rel}")
    if not gfont_noscript:
        errors.append(f"MISSING GOOGLE FONTS NOSCRIPT FALLBACK in {rel}")

    if not is_topic:
        return errors

    # 3. Topic-specific conditional KaTeX checks
    has_latex = topic_has_latex(html_text)
    katex_links = [
        l for l in parser.links
        if "katex" in str(l["href"]).lower() or "cdn.jsdelivr.net" in str(l["href"]).lower()
    ]
    katex_scripts = [
        s for s in parser.scripts
        if "katex" in str(s["src"]).lower() or "cdn.jsdelivr.net" in str(s["src"]).lower()
    ]

    if not has_latex:
        for l in katex_links:
            errors.append(f"UNUSED KATEX/JSDELIVR LINK ON MATH-FREE PAGE {rel}: {l['href']}")
        for s in katex_scripts:
            errors.append(f"UNUSED KATEX/JSDELIVR SCRIPT ON MATH-FREE PAGE {rel}: {s['src']}")
    else:
        has_jsdelivr_preconnect = any(
            "preconnect" in l["rel"] and "cdn.jsdelivr.net" in str(l["href"]).lower()
            for l in parser.links
        )
        if not has_jsdelivr_preconnect:
            errors.append(f"MISSING JSDELIVR PRECONNECT HINT in {rel}")

        katex_css_async = any(
            "katex.min.css" in str(l["href"]) and _is_non_blocking_stylesheet(l)
            for l in parser.links
        )
        katex_css_noscript = any(
            "katex.min.css" in str(l["href"]) and l["in_noscript"] and "stylesheet" in l["rel"]
            for l in parser.links
        )
        if not katex_css_async:
            errors.append(f"MISSING NON-BLOCKING KATEX CSS in {rel}")
        if not katex_css_noscript:
            errors.append(f"MISSING KATEX CSS NOSCRIPT FALLBACK in {rel}")

        has_deferred_katex_js = any(
            "katex.min.js" in str(s["src"]) and bool(s["defer"])
            for s in parser.scripts
        )
        has_deferred_autorender = any(
            "auto-render.min.js" in str(s["src"]) and bool(s["defer"])
            for s in parser.scripts
        )
        if not has_deferred_katex_js:
            errors.append(f"MISSING DEFERRED KATEX.MIN.JS in {rel}")
        if not has_deferred_autorender:
            errors.append(f"MISSING DEFERRED AUTO-RENDER.MIN.JS in {rel}")

    return errors


def main() -> int:
    manifest = json.loads((ROOT / "topics.json").read_text(encoding="utf-8"))
    topics = manifest["topics"]
    errors: list[str] = []

    pages = [ROOT / "index.html"] + [ROOT / "topics" / t["slug"] / "index.html" for t in topics]
    slugs = [t["slug"] for t in topics]

    for page in pages:
        if not page.exists():
            errors.append(f"MISSING PAGE: {page.relative_to(ROOT)}")
            continue
        html = page.read_text(encoding="utf-8")
        rel = page.relative_to(ROOT)

        # Check all local href/src resolve to real files
        for attr, val in re.findall(r'\b(href|src)="([^"]+)"', html):
            if not is_local_ref(val):
                continue
            clean = val.split("#", 1)[0].split("?", 1)[0]
            if not clean:
                continue
            target = (page.parent / clean).resolve()
            if not target.exists():
                errors.append(f"BROKEN {attr} in {rel}: {val}")

        # Check unified navbar presence & links to all topics
        if "a2z-hub-nav" not in html:
            errors.append(f"MISSING HUB NAV in {rel}")
        for slug in slugs:
            if f"topics/{slug}/index.html" not in html:
                errors.append(f"NAV MISSING LINK to {slug} in {rel}")

        # Check shared dual-ring focus stylesheet link coverage
        expected_focus_href = "shared/focus.css" if page == ROOT / "index.html" else "../../shared/focus.css"
        if f'href="{expected_focus_href}"' not in html:
            errors.append(f"MISSING FOCUS STYLESHEET ({expected_focus_href}) in {rel}")

        # Check non-blocking third-party stylesheets and conditional KaTeX loading
        errors.extend(audit_head_assets(html, rel, is_topic=(page != ROOT / "index.html")))

        # Topic-specific checks
        if page != ROOT / "index.html":
            if 'href="assets/style.css"' in html or 'src="assets/core.js"' in html:
                errors.append(f"STALE UNSHARED ASSET REF in {rel}")
            if "../../shared/v1/" in html:
                errors.append(f"LEGACY V1 ASSET REF in {rel}")
            if 'href="../../shared/v2/style.css"' not in html:
                errors.append(f"MISSING V2 STYLESHEET in {rel}")
            if 'src="../../shared/v2/core.js"' not in html:
                errors.append(f"MISSING V2 CORE SCRIPT in {rel}")
            if '<meta name="color-scheme" content="light dark">' not in html:
                errors.append(f"MISSING COLOR-SCHEME META in {rel}")
            if 'localStorage.getItem("os-theme")' not in html and "localStorage.getItem('os-theme')" not in html:
                errors.append(f"MISSING OS-THEME BOOTSTRAP SCRIPT in {rel}")
            if 'id="scroll-progress"' not in html:
                errors.append(f"MISSING SCROLL-PROGRESS BAR in {rel}")
            if 'class="masthead-sticky"' not in html:
                errors.append(f"MISSING MASTHEAD-STICKY in {rel}")
            if 'class="masthead"' not in html:
                errors.append(f"MISSING MASTHEAD WRAPPER in {rel}")
            if 'class="hero-meta"' not in html:
                errors.append(f"MISSING HERO-META PILLS in {rel}")
            if 'class="site-head"' in html:
                errors.append(f"LEGACY SITE-HEAD MARKUP in {rel}")
            if 'class="part-header"' in html:
                errors.append(f"LEGACY PART-HEADER MARKUP in {rel}")
            for cap in re.findall(r"<figcaption[^>]*>(.*?)</figcaption>", html, re.S):
                if re.match(r"^\s*(?:Figure\b|Fig\.)", cap, re.I):
                    snippet = cap.strip()[:60]
                    errors.append(f"HARDCODED FIGURE PREFIX in {rel}: {snippet!r}")
            tdir = page.parent / "assets"
            for vf in sorted(tdir.glob("viz-*.js")):
                if vf.name not in html:
                    errors.append(f"UNREFERENCED VIZ SCRIPT in {rel}: {vf.name}")

    # Verify root index links to all topics & manifest uses v2
    idx_html = (ROOT / "index.html").read_text(encoding="utf-8")
    for t in topics:
        if t.get("styleVersion") != "v2":
            errors.append(f"MANIFEST NOT V2 for {t['slug']}: {t.get('styleVersion')!r}")
        if t["title"] not in idx_html and t["shortTitle"] not in idx_html:
            errors.append(f"INDEX MISSING CARD for {t['slug']}")

    # Verify embedded chapter index, placeholder examples, and target chapter concepts
    idx_match = re.search(
        r'<script id="hub-chapter-index" type="application/json">(.*?)</script>',
        idx_html,
        re.S,
    )
    if not idx_match:
        errors.append("INDEX MISSING #hub-chapter-index JSON payload")
    else:
        raw_json = idx_match.group(1).replace("<\\/", "</")
        if len(raw_json.encode("utf-8")) > 30 * 1024:
            errors.append(
                f"CHAPTER INDEX PAYLOAD TOO LARGE: {len(raw_json.encode('utf-8'))} bytes (> 30 KB)"
            )
        try:
            chapter_index = json.loads(raw_json)
        except json.JSONDecodeError as exc:
            errors.append(f"INVALID CHAPTER INDEX JSON: {exc}")
            chapter_index = {}

        total_expected = sum(t.get("chapters", 0) for t in topics)
        total_indexed = sum(len(v) for v in chapter_index.values())
        if total_indexed != total_expected:
            errors.append(
                f"CHAPTER INDEX COUNT MISMATCH: indexed {total_indexed}, expected {total_expected}"
            )

        topic_haystacks: dict[str, str] = {}
        for t in topics:
            slug = t["slug"]
            chs = chapter_index.get(slug, [])
            if len(chs) != t.get("chapters", 0):
                errors.append(
                    f"CHAPTER COUNT MISMATCH for {slug}: indexed {len(chs)}, expected {t.get('chapters', 0)}"
                )
            topic_file = (ROOT / "topics" / slug / "index.html").read_text(encoding="utf-8")
            for ch in chs:
                ch_id = ch[0]
                if f'id="{ch_id}"' not in topic_file:
                    errors.append(f"BROKEN CHAPTER ANCHOR #{ch_id} in {slug}")
            ch_text = " ".join(f"{c[2]} {c[3] if len(c) > 3 else ''}" for c in chs)
            topic_haystacks[slug] = (
                f"{t['shortTitle']} {t['title']} {t['description']} {t['category']} {ch_text}"
            ).lower()

        placeholder_m = re.search(r'id="hub-search"[^>]*placeholder="([^"]+)"', idx_html)
        if not placeholder_m:
            errors.append("INDEX MISSING #hub-search placeholder")
        else:
            placeholder = placeholder_m.group(1)
            if "arima" in placeholder.lower():
                errors.append("STALE PLACEHOLDER EXAMPLE: ARIMA still present in #hub-search placeholder")
            ex_m = re.search(r"\(e\.g\.\s*([^)]+)\)", placeholder)
            if ex_m:
                for ex in [p.strip() for p in ex_m.group(1).split(",") if p.strip()]:
                    if not any(ex.lower() in hay for hay in topic_haystacks.values()):
                        errors.append(f"DEAD PLACEHOLDER EXAMPLE: '{ex}' matches 0 topics")

        required_queries = {
            "AR(1)": "cfa-l2-quants",
            "Dickey-Fuller": "cfa-l2-quants",
            "Lasso": "cfa-l2-quants",
            "PCA": "cfa-l2-quants",
            "Dijkstra": "networks-fundamentals",
            "WAL": "storage-engines",
            "Bloom": "system-design",
        }
        for query, expected_slug in required_queries.items():
            ql = query.lower()
            chs = chapter_index.get(expected_slug, [])
            if not any(ql in f"{c[2]} {c[3] if len(c) > 3 else ''}".lower() for c in chs):
                errors.append(f"MISSING CHAPTER MATCH: '{query}' did not match any chapter in {expected_slug}")

    if errors:
        print(f"FAIL ({len(errors)} error(s)):")
        for e in errors:
            print(f"  - {e}")
        return 1

    print(f"PASS: Verified root hub + {len(topics)} topics, all local links/assets/viz scripts, chapter index & navbars intact.")
    return 0


if __name__ == "__main__":
    sys.exit(main())
