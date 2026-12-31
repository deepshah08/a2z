#!/usr/bin/env python3
"""Static integrity check for the unified A2Z Field Guides Hub."""

from __future__ import annotations

import json
import pathlib
import re
import sys

ROOT = pathlib.Path(__file__).resolve().parent.parent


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

        # Check unified navbar presence & links to all topics
        if "a2z-hub-nav" not in html:
            errors.append(f"MISSING HUB NAV in {rel}")
        for slug in slugs:
            if f"topics/{slug}/index.html" not in html:
                errors.append(f"NAV MISSING LINK to {slug} in {rel}")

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

    if errors:
        print(f"FAIL ({len(errors)} error(s)):")
        for e in errors:
            print(f"  - {e}")
        return 1

    print(f"PASS: Verified root hub + {len(topics)} topics, all local links/assets/viz scripts & navbars intact.")
    return 0


if __name__ == "__main__":
    sys.exit(main())
