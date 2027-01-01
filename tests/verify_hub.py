#!/usr/bin/env python3
"""Static integrity check for the unified A2Z Field Guides Hub."""

from __future__ import annotations

import argparse
import base64
import binascii
import hashlib
from html.parser import HTMLParser
import json
import pathlib
import re
import sys
from urllib.error import URLError
from urllib.parse import urlparse
import urllib.request

ROOT = pathlib.Path(__file__).resolve().parent.parent

SRI_TOKEN_RE = re.compile(r"^(sha256|sha384|sha512)-([A-Za-z0-9+/]+={0,2})$")
SRI_DIGEST_BYTES: dict[str, int] = {
    "sha256": 32,
    "sha384": 48,
    "sha512": 64,
}
STATIC_CDN_HOSTS = {
    "cdn.jsdelivr.net",
    "cdnjs.cloudflare.com",
    "unpkg.com",
}
PINNED_CDN_SRI: dict[str, str] = {
    "https://cdn.jsdelivr.net/npm/katex@0.16.11/dist/katex.min.css": (
        "sha384-nB0miv6/jRmo5UMMR1wu3Gz6NLsoTkbqJghGIsx//Rlm+ZU03BU6SQNC66uf4l5+"
    ),
    "https://cdn.jsdelivr.net/npm/katex@0.16.11/dist/katex.min.js": (
        "sha384-7zkQWkzuo3B5mTepMUcHkMB5jZaolc2xDwL6VFqjFALcbeS9Ggm/Yr2r3Dy4lfFg"
    ),
    "https://cdn.jsdelivr.net/npm/katex@0.16.11/dist/contrib/auto-render.min.js": (
        "sha384-43gviWU0YVjaDtb/GhzOouOXtZMP/7XUzwPTstBeZFe/+rCMvRwr4yROQP43s0Xk"
    ),
}


def parse_sri_tokens(integrity: str) -> tuple[list[tuple[str, bytes]], list[str]]:
    """Parse and strictly validate SRI tokens (algorithm, canonical base64, digest byte length)."""
    tokens = integrity.split()
    if not tokens:
        return [], ["empty integrity attribute"]

    parsed: list[tuple[str, bytes]] = []
    errors: list[str] = []
    for token in tokens:
        match = SRI_TOKEN_RE.match(token)
        if not match:
            errors.append(f"invalid SRI token syntax: {token!r}")
            continue
        algo, b64_digest = match.group(1), match.group(2)
        try:
            raw_digest = base64.b64decode(b64_digest, validate=True)
        except (binascii.Error, ValueError):
            errors.append(f"invalid base64 in SRI token: {token!r}")
            continue
        if base64.b64encode(raw_digest).decode("ascii") != b64_digest:
            errors.append(f"non-canonical base64 in SRI token: {token!r}")
            continue
        expected_len = SRI_DIGEST_BYTES[algo]
        if len(raw_digest) != expected_len:
            errors.append(
                f"invalid {algo} digest length ({len(raw_digest)} bytes, expected {expected_len}): {token!r}"
            )
            continue
        parsed.append((algo, raw_digest))
    return parsed, errors


class _ExternalAssetSRIParser(HTMLParser):
    """Collects static CDN <script>/<link rel='stylesheet'> tags and any external tag declaring integrity."""

    def __init__(self) -> None:
        super().__init__(convert_charrefs=True)
        self.checked_tags: list[tuple[str, str, dict[str, str], bool]] = []

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        tag_l = tag.lower()
        if tag_l not in ("script", "link"):
            return
        attr_map = {k.lower(): (v if v is not None else "") for k, v in attrs}
        has_integrity = bool(attr_map.get("integrity", "").strip())
        if tag_l == "script":
            src = attr_map.get("src", "").strip()
            if src.startswith(("https://", "http://", "//")):
                parsed = urlparse("https:" + src if src.startswith("//") else src)
                is_static_cdn = (parsed.hostname or "").lower() in STATIC_CDN_HOSTS
                if is_static_cdn or has_integrity:
                    self.checked_tags.append(("script", src, attr_map, is_static_cdn))
        elif tag_l == "link":
            rel_tokens = {tok.lower() for tok in attr_map.get("rel", "").split()}
            href = attr_map.get("href", "").strip()
            if "stylesheet" in rel_tokens and href.startswith(("https://", "http://", "//")):
                parsed = urlparse("https:" + href if href.startswith("//") else href)
                is_static_cdn = (parsed.hostname or "").lower() in STATIC_CDN_HOSTS
                if is_static_cdn or has_integrity:
                    self.checked_tags.append(("link", href, attr_map, is_static_cdn))

    def handle_startendtag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        self.handle_starttag(tag, attrs)


def _fetch_cdn_bytes(url: str, cache: dict[str, bytes]) -> bytes:
    if url not in cache:
        with urllib.request.urlopen(url, timeout=15) as resp:
            cache[url] = resp.read()
    return cache[url]


def check_external_sri(
    html: str,
    label: str,
    *,
    verify_cdn: bool = False,
    _cdn_cache: dict[str, bytes] | None = None,
) -> list[str]:
    """Validate SRI hashes and crossorigin='anonymous' on static CDN assets and integrity-bearing external tags."""
    parser = _ExternalAssetSRIParser()
    parser.feed(html)
    parser.close()

    cdn_cache = _cdn_cache if _cdn_cache is not None else {}
    errors: list[str] = []
    for tag, url, attr_map, require_sri in parser.checked_tags:
        integrity = attr_map.get("integrity", "").strip()
        crossorigin = attr_map.get("crossorigin", "").strip().lower()
        if not integrity:
            if require_sri:
                errors.append(f"MISSING SRI INTEGRITY on external <{tag}> in {label}: {url}")
        else:
            parsed_tokens, token_errors = parse_sri_tokens(integrity)
            for err in token_errors:
                errors.append(f"INVALID SRI INTEGRITY on external <{tag}> in {label}: {url} ({err})")
            if not token_errors:
                norm_url = "https:" + url if url.startswith("//") else url
                pinned = PINNED_CDN_SRI.get(norm_url)
                if pinned and pinned not in integrity.split():
                    errors.append(
                        f"SRI DIGEST MISMATCH on external <{tag}> in {label}: {url} "
                        f"(expected {pinned!r}, got {integrity!r})"
                    )
                if verify_cdn:
                    try:
                        body = _fetch_cdn_bytes(norm_url, cdn_cache)
                    except (URLError, OSError) as exc:
                        errors.append(
                            f"CDN FETCH FAILED for <{tag}> in {label}: {url} ({exc})"
                        )
                    else:
                        for algo, raw_digest in parsed_tokens:
                            actual_digest = hashlib.new(algo, body).digest()
                            if actual_digest != raw_digest:
                                actual_sri = f"{algo}-{base64.b64encode(actual_digest).decode('ascii')}"
                                declared_sri = f"{algo}-{base64.b64encode(raw_digest).decode('ascii')}"
                                errors.append(
                                    f"CDN SRI DIGEST MISMATCH on external <{tag}> in {label}: {url} "
                                    f"(actual {actual_sri!r}, declared {declared_sri!r})"
                                )
        if (require_sri or integrity) and crossorigin != "anonymous":
            errors.append(
                f'MISSING crossorigin="anonymous" on external <{tag}> in {label}: {url}'
            )
    return errors


def is_local_ref(url: str) -> bool:
    if not url or url.startswith(("#", "http://", "https://", "mailto:", "data:", "javascript:")):
        return False
    return True


def main(argv: list[str] | None = None) -> int:
    arg_parser = argparse.ArgumentParser(description="Verify A2Z Field Guides Hub static integrity.")
    arg_parser.add_argument(
        "--verify-cdn",
        action="store_true",
        help="Fetch external SRI-protected CDN assets and verify exact digest bytes against live responses.",
    )
    args = arg_parser.parse_args(argv)
    cdn_cache: dict[str, bytes] = {}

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

        # Check SRI integrity & crossorigin="anonymous" on external CDN scripts and stylesheets
        errors.extend(
            check_external_sri(html, str(rel), verify_cdn=args.verify_cdn, _cdn_cache=cdn_cache)
        )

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
            errors.extend(
                check_external_sri(
                    tpl_match.group(0),
                    "pipeline/scaffold.js",
                    verify_cdn=args.verify_cdn,
                    _cdn_cache=cdn_cache,
                )
            )

    if errors:
        print(f"FAIL ({len(errors)} error(s)):")
        for e in errors:
            print(f"  - {e}")
        return 1

    print(f"PASS: Verified root hub + {len(topics)} topics, all local links/assets/viz scripts, chapter index & navbars intact.")
    return 0


if __name__ == "__main__":
    sys.exit(main())
