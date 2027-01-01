#!/usr/bin/env python3
"""Static integrity check for the unified A2Z Field Guides Hub."""

from __future__ import annotations

from html.parser import HTMLParser
import json
import pathlib
import re
import sys
from urllib.parse import urlparse

ROOT = pathlib.Path(__file__).resolve().parent.parent

SRI_RE = re.compile(
    r"^sha(?:256|384|512)-[A-Za-z0-9+/]+={0,2}"
    r"(?:\s+sha(?:256|384|512)-[A-Za-z0-9+/]+={0,2})*$"
)
CDN_STYLESHEET_HOSTS = {
    "cdn.jsdelivr.net",
    "cdnjs.cloudflare.com",
    "unpkg.com",
}


class _ExternalAssetSRIParser(HTMLParser):
    """Collects external <script> and CDN <link rel="stylesheet"> tags."""

    def __init__(self) -> None:
        super().__init__(convert_charrefs=True)
        self.checked_tags: list[tuple[str, str, dict[str, str]]] = []

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        tag_l = tag.lower()
        if tag_l not in ("script", "link"):
            return
        attr_map = {k.lower(): (v if v is not None else "") for k, v in attrs}
        if tag_l == "script":
            src = attr_map.get("src", "").strip()
            if src.startswith(("https://", "http://", "//")):
                self.checked_tags.append(("script", src, attr_map))
        elif tag_l == "link":
            rel_tokens = {tok.lower() for tok in attr_map.get("rel", "").split()}
            href = attr_map.get("href", "").strip()
            if "stylesheet" in rel_tokens and href.startswith(("https://", "http://", "//")):
                parsed = urlparse("https:" + href if href.startswith("//") else href)
                if (parsed.hostname or "").lower() in CDN_STYLESHEET_HOSTS:
                    self.checked_tags.append(("link", href, attr_map))

    def handle_startendtag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        self.handle_starttag(tag, attrs)


def check_external_sri(html: str, label: str) -> list[str]:
    """Fail if any external <script> or CDN stylesheet <link> lacks valid SRI or crossorigin."""
    parser = _ExternalAssetSRIParser()
    parser.feed(html)
    parser.close()

    errors: list[str] = []
    for tag, url, attr_map in parser.checked_tags:
        integrity = attr_map.get("integrity", "").strip()
        crossorigin = attr_map.get("crossorigin", "").strip().lower()
        if not integrity:
            errors.append(f"MISSING SRI INTEGRITY on external <{tag}> in {label}: {url}")
        elif not SRI_RE.match(integrity):
            errors.append(f"INVALID SRI INTEGRITY on external <{tag}> in {label}: {url} ({integrity!r})")
        if crossorigin != "anonymous":
            errors.append(
                f'MISSING crossorigin="anonymous" on external <{tag}> in {label}: {url}'
            )
    return errors


def is_local_ref(url: str) -> bool:
    if not url or url.startswith(("#", "http://", "https://", "mailto:", "data:", "javascript:")):
        return False
    return True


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

        # Check SRI integrity & crossorigin="anonymous" on external scripts and CDN stylesheets
        errors.extend(check_external_sri(html, str(rel)))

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

    # Check SRI integrity & crossorigin="anonymous" on scaffold HTML template
    scaffold_path = ROOT / "pipeline" / "scaffold.js"
    if scaffold_path.exists():
        scaffold_text = scaffold_path.read_text(encoding="utf-8")
        tpl_match = re.search(r"<!DOCTYPE html>.*?</html>", scaffold_text, re.S | re.I)
        if tpl_match:
            errors.extend(check_external_sri(tpl_match.group(0), "pipeline/scaffold.js"))

    if errors:
        print(f"FAIL ({len(errors)} error(s)):")
        for e in errors:
            print(f"  - {e}")
        return 1

    print(f"PASS: Verified root hub + {len(topics)} topics, all local links/assets/viz scripts, chapter index & navbars intact.")
    return 0


if __name__ == "__main__":
    sys.exit(main())
