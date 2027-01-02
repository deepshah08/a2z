#!/usr/bin/env python3
"""Generate unified A2Z Hub index.html and inject shared switcher navbars into all topics."""

from __future__ import annotations

import html
from html.parser import HTMLParser
import json
import pathlib
import re

ROOT = pathlib.Path(__file__).resolve().parent.parent
MANIFEST_PATH = ROOT / "topics.json"

NAV_START = "<!-- A2Z-HUB-NAV:START -->"
NAV_END = "<!-- A2Z-HUB-NAV:END -->"
CSS_MARKER = "<!-- A2Z-HUB-CSS -->"

PLACEHOLDER_EXAMPLES = ["Raft", "TLB", "ZGC", "Reed-Solomon", "Dickey-Fuller"]
EMPTY_STATE_SUGGESTIONS = ["Dickey-Fuller", "Raft", "TLB", "Bloom"]


def _clean_chapter_title(raw: str) -> str:
    """Normalize whitespace and clean simple inline LaTeX delimiters for plain-text display."""
    text = " ".join(raw.split())
    if "$" in text:
        text = re.sub(r"\$([^$]+)\$", r"\1", text)
        text = text.replace(r"\times", "×").replace(r"\cdot", "·")
        text = re.sub(r"\^\{([^}]+)\}", r"^\1", text)
    return " ".join(text.split())


class _ChapterHTMLParser(HTMLParser):
    """Stdlib HTML parser extracting chapter anchor IDs, numbers, titles, tags, and TOC labels."""

    def __init__(self, require_chapter_class: bool = True) -> None:
        super().__init__(convert_charrefs=True)
        self.require_chapter_class = require_chapter_class
        self.chapters: list[dict[str, str]] = []
        self.toc_labels: dict[str, str] = {}
        self._depth = 0
        self._in_chapter = False
        self._chapter_depth = 0
        self._cur: dict[str, str] | None = None
        self._capture_field: str | None = None
        self._capture_depth = 0
        self._capture_buf: list[str] = []
        self._toc_href: str | None = None
        self._toc_depth = 0
        self._toc_buf: list[str] = []

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        self._depth += 1
        attr_map = dict(attrs)
        cls_tokens = (attr_map.get("class") or "").split()
        el_id = (attr_map.get("id") or "").strip()

        if tag == "a" and not self._in_chapter:
            href = (attr_map.get("href") or "").strip()
            if href.startswith("#") and len(href) > 1:
                self._toc_href = href[1:]
                self._toc_depth = self._depth
                self._toc_buf = []

        if not self._in_chapter and tag in ("section", "article") and el_id:
            if not self.require_chapter_class or "chapter" in cls_tokens:
                self._in_chapter = True
                self._chapter_depth = self._depth
                self._cur = {"id": el_id, "num": "", "tag": "", "title": ""}
                return

        if self._in_chapter and self._cur is not None and self._capture_field is None:
            if not self._cur["title"] and tag in ("h2", "h3"):
                self._capture_field = "title"
                self._capture_depth = self._depth
                self._capture_buf = []
            elif not self._cur["num"] and "ch-num" in cls_tokens:
                self._capture_field = "num"
                self._capture_depth = self._depth
                self._capture_buf = []
            elif not self._cur["tag"] and "ch-tag" in cls_tokens:
                self._capture_field = "tag"
                self._capture_depth = self._depth
                self._capture_buf = []

    def handle_data(self, data: str) -> None:
        if self._capture_field is not None:
            self._capture_buf.append(data)
        if self._toc_href is not None:
            self._toc_buf.append(data)

    def handle_endtag(self, tag: str) -> None:
        if self._toc_href is not None:
            if self._depth == self._toc_depth and tag == "a":
                label = " ".join("".join(self._toc_buf).split())
                if label and self._toc_href not in self.toc_labels:
                    self.toc_labels[self._toc_href] = label
                self._toc_href = None
                self._toc_buf = []
            elif tag == "span":
                self._toc_buf.append(" ")

        if self._capture_field is not None and self._depth == self._capture_depth:
            val = " ".join("".join(self._capture_buf).split())
            if self._cur is not None:
                self._cur[self._capture_field] = val
            self._capture_field = None
            self._capture_buf = []

        if self._in_chapter and self._depth == self._chapter_depth and tag in ("section", "article"):
            if self._cur is not None and self._cur["title"]:
                self.chapters.append(self._cur)
            self._in_chapter = False
            self._cur = None

        self._depth = max(0, self._depth - 1)


def extract_topic_chapters(topic_html: str) -> list[list[str]]:
    """Extract compact chapter tuples [id, num, title] or [id, num, title, extra] from a topic guide."""
    parser = _ChapterHTMLParser(require_chapter_class=True)
    parser.feed(topic_html)
    raw_chapters = parser.chapters
    toc_labels = parser.toc_labels

    if not raw_chapters:
        fallback = _ChapterHTMLParser(require_chapter_class=False)
        fallback.feed(topic_html)
        raw_chapters = fallback.chapters
        if not toc_labels:
            toc_labels = fallback.toc_labels

    result: list[list[str]] = []
    for idx, ch in enumerate(raw_chapters, start=1):
        ch_id = ch["id"]
        raw_num = ch["num"].strip()
        num = raw_num.lstrip("0") or raw_num if raw_num.isdigit() else (raw_num or str(idx))
        title = _clean_chapter_title(ch["title"])
        title_lower = title.lower()

        seen_extra: set[str] = set()
        extra_tokens: list[str] = []
        for candidate in (ch["tag"], toc_labels.get(ch_id, "")):
            cleaned = _clean_chapter_title(candidate)
            if not cleaned:
                continue
            # Strip leading chapter number prefix from TOC labels (e.g. "12 WAL & ...")
            cleaned = re.sub(r"^\d+\s+", "", cleaned).strip()
            for token in re.findall(r"[A-Za-z0-9][A-Za-z0-9._/+-]*", cleaned):
                tl = token.lower()
                if len(tl) < 2 or tl in title_lower or tl in seen_extra:
                    continue
                seen_extra.add(tl)
                extra_tokens.append(token)

        entry = [ch_id, num, title]
        if extra_tokens:
            entry.append(" ".join(extra_tokens))
        result.append(entry)

    return result


def validate_search_examples(
    examples: list[str],
    card_search_blobs: dict[str, str],
    label: str = "search placeholder",
) -> None:
    """Fail the build if any advertised search example matches zero topic cards."""
    missing = [
        ex for ex in examples
        if not any(ex.lower() in blob for blob in card_search_blobs.values())
    ]
    if missing:
        raise ValueError(
            f"Build check failed: {label} example(s) matched 0 topic cards: {', '.join(missing)}"
        )


class _VizFigureParser(HTMLParser):
    """Extract all figure[data-viz] elements and their direct figcaption text."""

    def __init__(self) -> None:
        super().__init__(convert_charrefs=True)
        self.figures: list[dict[str, str | bool]] = []
        self._depth = 0
        self._fig_stack: list[dict[str, object]] = []

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        self._depth += 1
        tag_l = tag.lower()
        attr_map = {k.lower(): (v if v is not None else "") for k, v in attrs}
        if tag_l == "figure" and "data-viz" in attr_map:
            self._fig_stack.append({
                "viz": attr_map["data-viz"].strip(),
                "depth": self._depth,
                "in_cap": False,
                "cap_depth": 0,
                "cap_buf": [],
                "has_cap": False,
            })
        elif tag_l == "figcaption" and self._fig_stack:
            top = self._fig_stack[-1]
            if not top["in_cap"]:
                top["in_cap"] = True
                top["cap_depth"] = self._depth
                top["has_cap"] = True

    def handle_data(self, data: str) -> None:
        if self._fig_stack:
            top = self._fig_stack[-1]
            if top["in_cap"]:
                cap_buf = top["cap_buf"]
                if isinstance(cap_buf, list):
                    cap_buf.append(data)

    def handle_endtag(self, tag: str) -> None:
        tag_l = tag.lower()
        if self._fig_stack:
            top = self._fig_stack[-1]
            if tag_l == "figcaption" and top["in_cap"] and self._depth == top["cap_depth"]:
                top["in_cap"] = False
            elif tag_l == "figure" and self._depth == top["depth"]:
                cap_buf = top["cap_buf"]
                cap_text = " ".join("".join(cap_buf).split()) if isinstance(cap_buf, list) else ""
                self.figures.append({
                    "viz": str(top["viz"]),
                    "has_figcaption": bool(top["has_cap"]),
                    "caption_text": cap_text,
                })
                self._fig_stack.pop()
        self._depth = max(0, self._depth - 1)


def _skip_js_ws_and_comments(src: str, pos: int) -> int:
    n = len(src)
    while pos < n:
        ch = src[pos]
        if ch.isspace():
            pos += 1
        elif src.startswith("//", pos):
            nl = src.find("\n", pos + 2)
            pos = n if nl == -1 else nl + 1
        elif src.startswith("/*", pos):
            end = src.find("*/", pos + 2)
            pos = n if end == -1 else end + 2
        else:
            break
    return pos


def _scan_js_string(src: str, pos: int) -> tuple[str, int]:
    """Scan a JS string literal starting at pos; return (raw_inner_text, next_pos)."""
    quote = src[pos]
    pos += 1
    out: list[str] = []
    n = len(src)
    while pos < n:
        ch = src[pos]
        if ch == "\\" and pos + 1 < n:
            out.append(src[pos + 1])
            pos += 2
            continue
        if ch == quote:
            return "".join(out), pos + 1
        out.append(ch)
        pos += 1
    return "".join(out), n


def _scan_balanced_delim(src: str, pos: int, open_ch: str, close_ch: str) -> int:
    """Given src[pos] == open_ch, return index right after matching close_ch (or len(src))."""
    n = len(src)
    depth = 0
    while pos < n:
        ch = src[pos]
        if ch in ("'", '"', "`"):
            _, pos = _scan_js_string(src, pos)
            continue
        if src.startswith("//", pos):
            nl = src.find("\n", pos + 2)
            pos = n if nl == -1 else nl + 1
            continue
        if src.startswith("/*", pos):
            end = src.find("*/", pos + 2)
            pos = n if end == -1 else end + 2
            continue
        if ch == open_ch:
            depth += 1
        elif ch == close_ch:
            depth -= 1
            if depth == 0:
                return pos + 1
        pos += 1
    return n


def _extract_js_register_bodies(js_source: str) -> dict[str, list[str]]:
    """Map visualizer name -> list of OS.register(name, ...) call bodies."""
    bodies: dict[str, list[str]] = {}
    for m in re.finditer(r"\bOS\.register\s*\(", js_source):
        open_idx = m.end() - 1
        pos = _skip_js_ws_and_comments(js_source, m.end())
        if pos >= len(js_source) or js_source[pos] not in ("'", '"', "`"):
            continue
        viz_name, _ = _scan_js_string(js_source, pos)
        end_idx = _scan_balanced_delim(js_source, open_idx, "(", ")")
        bodies.setdefault(viz_name, []).append(js_source[open_idx:end_idx])
    return bodies


def _canvas_opts_has_explicit_a11y(opts_src: str) -> bool:
    """Return True if an OS.canvas options object literal sets non-empty label or decorative: true."""
    inner = opts_src.strip()
    if not (inner.startswith("{") and inner.endswith("}")):
        return False
    body = inner[1:-1]
    n = len(body)
    pos = 0
    depth_brace = 0
    depth_paren = 0
    depth_bracket = 0

    while pos < n:
        pos = _skip_js_ws_and_comments(body, pos)
        if pos >= n:
            break
        if depth_brace == 0 and depth_paren == 0 and depth_bracket == 0:
            key = ""
            if body[pos] in ("'", '"'):
                key, next_pos = _scan_js_string(body, pos)
            else:
                km = re.match(r"[A-Za-z_$][A-Za-z0-9_$]*", body[pos:])
                if km:
                    key = km.group(0)
                    next_pos = pos + len(key)
                else:
                    next_pos = pos
            if key:
                colon_pos = _skip_js_ws_and_comments(body, next_pos)
                if colon_pos < n and body[colon_pos] == ":":
                    val_start = _skip_js_ws_and_comments(body, colon_pos + 1)
                    if key == "decorative":
                        if re.match(r"true\b", body[val_start:]):
                            return True
                    elif key == "label":
                        if val_start < n and body[val_start] in ("'", '"', "`"):
                            label_text, _ = _scan_js_string(body, val_start)
                            if label_text.strip():
                                return True
                        elif val_start < n and not re.match(r"(?:null|undefined|false)\b", body[val_start:]):
                            return True

        ch = body[pos]
        if ch in ("'", '"', "`"):
            _, pos = _scan_js_string(body, pos)
            continue
        if ch == "{":
            depth_brace += 1
        elif ch == "}":
            depth_brace = max(0, depth_brace - 1)
        elif ch == "(":
            depth_paren += 1
        elif ch == ")":
            depth_paren = max(0, depth_paren - 1)
        elif ch == "[":
            depth_bracket += 1
        elif ch == "]":
            depth_bracket = max(0, depth_bracket - 1)
        pos += 1
    return False


def _extract_canvas_second_args(register_body: str) -> list[str]:
    """Extract the raw second-argument source string for each OS.canvas(host, opts) call."""
    args: list[str] = []
    for m in re.finditer(r"\bOS\.canvas\s*\(", register_body):
        open_idx = m.end() - 1
        end_idx = _scan_balanced_delim(register_body, open_idx, "(", ")")
        call_inner = register_body[m.end(): max(m.end(), end_idx - 1)]
        # Split top-level arguments by comma
        pos = 0
        n = len(call_inner)
        depth_b = depth_p = depth_k = 0
        comma_idx = -1
        while pos < n:
            ch = call_inner[pos]
            if ch in ("'", '"', "`"):
                _, pos = _scan_js_string(call_inner, pos)
                continue
            if call_inner.startswith("//", pos):
                nl = call_inner.find("\n", pos + 2)
                pos = n if nl == -1 else nl + 1
                continue
            if call_inner.startswith("/*", pos):
                end = call_inner.find("*/", pos + 2)
                pos = n if end == -1 else end + 2
                continue
            if ch == "{":
                depth_b += 1
            elif ch == "}":
                depth_b = max(0, depth_b - 1)
            elif ch == "(":
                depth_p += 1
            elif ch == ")":
                depth_p = max(0, depth_p - 1)
            elif ch == "[":
                depth_k += 1
            elif ch == "]":
                depth_k = max(0, depth_k - 1)
            elif ch == "," and depth_b == 0 and depth_p == 0 and depth_k == 0:
                comma_idx = pos
                break
            pos += 1
        if comma_idx == -1:
            args.append("")
        else:
            args.append(call_inner[comma_idx + 1:].strip())
    return args


def validate_canvas_accessibility(
    topics: list[dict],
    root: pathlib.Path = ROOT,
) -> None:
    """Verify every figure[data-viz] has a non-empty <figcaption> or explicit OS.canvas label/decorative."""
    errors: list[str] = []

    for topic in topics:
        slug = topic["slug"]
        idx_path = root / "topics" / slug / "index.html"
        rel_html = idx_path.relative_to(root)
        topic_html = idx_path.read_text(encoding="utf-8")

        parser = _VizFigureParser()
        parser.feed(topic_html)
        parser.close()

        uncaptioned = [fig for fig in parser.figures if not fig["caption_text"]]
        if not uncaptioned:
            continue

        # Load JS visualizer files for this topic only when needed
        assets_dir = root / "topics" / slug / "assets"
        js_files: list[pathlib.Path] = []
        seen_paths: set[pathlib.Path] = set()
        for name in topic.get("vizFiles", []):
            p = assets_dir / name
            if p.exists() and p not in seen_paths:
                js_files.append(p)
                seen_paths.add(p)
        if assets_dir.exists():
            for p in sorted(assets_dir.glob("viz-*.js")):
                if p not in seen_paths:
                    js_files.append(p)
                    seen_paths.add(p)

        reg_bodies: dict[str, list[str]] = {}
        for jf in js_files:
            js_text = jf.read_text(encoding="utf-8")
            for viz_name, blocks in _extract_js_register_bodies(js_text).items():
                reg_bodies.setdefault(viz_name, []).extend(blocks)

        for fig in uncaptioned:
            viz_name = str(fig["viz"])
            blocks = reg_bodies.get(viz_name, [])
            canvas_opts_list: list[str] = []
            for block in blocks:
                canvas_opts_list.extend(_extract_canvas_second_args(block))

            has_explicit = bool(canvas_opts_list) and all(
                _canvas_opts_has_explicit_a11y(opts_src) for opts_src in canvas_opts_list
            )
            if not has_explicit:
                cap_reason = "empty <figcaption>" if fig["has_figcaption"] else "missing <figcaption>"
                errors.append(
                    f"{rel_html}: figure[data-viz=\"{viz_name}\"] has {cap_reason} "
                    f"and no corresponding OS.canvas(...) call with non-empty opts.label or opts.decorative: true"
                )

    if errors:
        detail = "\n  - ".join(errors)
        raise ValueError(
            f"Build check failed: canvas accessibility violations detected ({len(errors)}):\n  - {detail}"
        )


def render_nav(topics: list[dict], active_slug: str | None, root_prefix: str) -> str:
    """Build the unified top switcher navbar HTML."""
    brand_cls = "a2z-hub-brand"
    brand_href = f"{root_prefix}index.html"
    links = []
    for t in topics:
        slug = t["slug"]
        cls = "a2z-hub-link is-active" if slug == active_slug else "a2z-hub-link"
        aria = ' aria-current="page"' if slug == active_slug else ""
        href = f"{root_prefix}topics/{slug}/index.html"
        label = html.escape(t["shortTitle"])
        links.append(f'      <a class="{cls}" href="{href}"{aria}>{label}</a>')

    links_html = "\n".join(links)
    return (
        f"{NAV_START}\n"
        f'<nav class="a2z-hub-nav" aria-label="A2Z Field Guides Navigation">\n'
        f'  <div class="a2z-hub-nav-inner">\n'
        f'    <a class="{brand_cls}" href="{brand_href}">&#8962; A2Z Hub</a>\n'
        f'    <div class="a2z-hub-links">\n'
        f"{links_html}\n"
        f"    </div>\n"
        f"  </div>\n"
        f"</nav>\n"
        f'<script defer src="{root_prefix}shared/hub-nav.js"></script>\n'
        f"{NAV_END}"
    )


def inject_topic_nav(topic: dict, topics: list[dict]) -> None:
    """Idempotently inject hub-nav.css and the topic switcher navbar into topics/<slug>/index.html."""
    idx_path = ROOT / "topics" / topic["slug"] / "index.html"
    content = idx_path.read_text(encoding="utf-8")

    # 1. Ensure shared/hub-nav.css and shared/focus.css links in <head>
    css_tag = (
        f'{CSS_MARKER}\n'
        f'  <link rel="stylesheet" href="../../shared/hub-nav.css">\n'
        f'  <link rel="stylesheet" href="../../shared/focus.css">'
    )
    if CSS_MARKER in content:
        content = re.sub(
            rf"{re.escape(CSS_MARKER)}\s*<link[^>]*hub-nav\.css[^>]*>(?:\s*<link[^>]*focus\.css[^>]*>)?",
            css_tag,
            content,
            count=1,
        )
    else:
        content = re.sub(r"</head>", f"  {css_tag}\n</head>", content, count=1, flags=re.I)

    # 2. Inject or replace nav right after <body>
    nav_html = render_nav(topics, active_slug=topic["slug"], root_prefix="../../")
    if NAV_START in content and NAV_END in content:
        content = re.sub(
            rf"{re.escape(NAV_START)}.*?{re.escape(NAV_END)}",
            nav_html,
            content,
            count=1,
            flags=re.S,
        )
    else:
        content = re.sub(r"(<body[^>]*>)", rf"\1\n{nav_html}", content, count=1, flags=re.I)

    idx_path.write_text(content, encoding="utf-8")


def build_hub_index(topics: list[dict]) -> dict[str, list[list[str]]]:
    """Generate the centralized root index.html landing page and return extracted chapter index."""
    categories = []
    for t in topics:
        if t["category"] not in categories:
            categories.append(t["category"])

    total_chapters = sum(t.get("chapters", 0) for t in topics)
    total_widgets = sum(t.get("vizWidgets", 0) for t in topics)

    filter_btns = [
        '      <button class="cat-btn is-active" data-cat="all" type="button" aria-pressed="true">All Topics</button>'
    ]
    for cat in categories:
        esc = html.escape(cat)
        filter_btns.append(
            f'      <button class="cat-btn" data-cat="{esc}" type="button" aria-pressed="false">{esc}</button>'
        )

    chapter_index: dict[str, list[list[str]]] = {}
    card_search_blobs: dict[str, str] = {}
    cards = []

    for t in topics:
        slug = t["slug"]
        topic_html = (ROOT / "topics" / slug / "index.html").read_text(encoding="utf-8")
        chapters = extract_topic_chapters(topic_html)
        chapter_index[slug] = chapters

        cat = html.escape(t["category"])
        title = html.escape(t["title"])
        desc = html.escape(t["description"])
        ver = html.escape(t["styleVersion"].upper())
        ch = t.get("chapters", 0)
        vz = t.get("vizWidgets", 0)

        meta_search_blob = " ".join(
            [
                t["shortTitle"],
                t["title"],
                t["description"],
                t["category"],
            ]
        ).lower()
        chapter_search_terms = " ".join(
            f"{c[2]} {c[3] if len(c) > 3 else ''}".strip() for c in chapters
        ).lower()
        card_search_blobs[slug] = f"{meta_search_blob} {chapter_search_terms}".strip()
        escaped_search = html.escape(meta_search_blob, quote=True)

        cards.append(
            f'    <article class="topic-card" data-slug="{html.escape(slug)}" '
            f'data-cat="{cat}" data-search="{escaped_search}">\n'
            f'      <div class="card-top">\n'
            f'        <span class="card-cat">{cat}</span>\n'
            f'        <span class="card-ver">{ver}</span>\n'
            f'      </div>\n'
            f'      <h2><a class="card-primary-link" href="topics/{slug}/index.html">{title}</a></h2>\n'
            f'      <p class="card-desc">{desc}</p>\n'
            f'      <div class="card-matches" hidden></div>\n'
            f'      <div class="card-meta">\n'
            f'        <span>{ch} chapters</span>\n'
            f'        <span>&middot;</span>\n'
            f'        <span>{vz} interactive figures</span>\n'
            f'        <span class="card-arrow" aria-hidden="true">Open &rarr;</span>\n'
            f'      </div>\n'
            f'    </article>'
        )

    validate_search_examples(PLACEHOLDER_EXAMPLES, card_search_blobs, label="search placeholder")
    validate_search_examples(EMPTY_STATE_SUGGESTIONS, card_search_blobs, label="empty-state suggestion")

    placeholder_text = (
        f"Search topics, concepts (e.g. {', '.join(PLACEHOLDER_EXAMPLES)})..."
    )
    suggestion_btns = [
        f'        <button class="suggestion-btn" type="button" data-query="{html.escape(ex, quote=True)}">{html.escape(ex)}</button>'
        for ex in EMPTY_STATE_SUGGESTIONS
    ]
    chapter_index_json = json.dumps(chapter_index, ensure_ascii=False, separators=(",", ":")).replace(
        "</", "<\\/"
    )

    nav_html = render_nav(topics, active_slug=None, root_prefix="")

    page = f"""<!doctype html>
<html lang="en">
<head>
  <meta charset="utf-8">
  <meta name="viewport" content="width=device-width, initial-scale=1, viewport-fit=cover">
  <title>A2Z Field Guides — Centralized Interactive Learning Hub</title>
  <meta name="description" content="Unified interactive engineering and quantitative field guides: Computer Architecture, OS, Performance, Networks, GC, Storage, Erasure Coding, Distributed Systems, System Design, and CFA L2 Quants.">
  <link rel="preconnect" href="https://fonts.googleapis.com">
  <link rel="preconnect" href="https://fonts.gstatic.com" crossorigin>
  <link href="https://fonts.googleapis.com/css2?family=Bricolage+Grotesque:opsz,wght@12..96,600..800&family=IBM+Plex+Mono:wght@400;500;600&family=IBM+Plex+Sans:wght@400;500;600;700&display=swap" rel="stylesheet">
  <link rel="stylesheet" href="shared/hub-nav.css">
  <link rel="stylesheet" href="shared/focus.css">
  <meta name="color-scheme" content="light dark">
  <script>
  {{
    const saved = localStorage.getItem("os-theme");
    if (saved) document.documentElement.setAttribute("data-theme", saved);
  }}
  </script>
  <style>
    :root {{
      --bg: #f8fafc;
      --surface: #ffffff;
      --surface-inset: #f2f4f7;
      --text: #0f172a;
      --muted: #475569;
      --border: rgba(15, 23, 42, 0.12);
      --border-subtle: rgba(15, 23, 42, 0.08);
      --accent: #2563eb;
      --accent-fg: #ffffff;
      --accent-soft: rgba(37, 99, 235, 0.1);
      --shadow: 0 4px 18px rgba(15, 23, 42, 0.05);
    }}
    :root[data-theme="dark"] {{
      --bg: #0b1120;
      --surface: #111827;
      --surface-inset: rgba(148, 163, 184, 0.08);
      --text: #f8fafc;
      --muted: #94a3b8;
      --border: rgba(148, 163, 184, 0.18);
      --border-subtle: rgba(148, 163, 184, 0.12);
      --accent: #60a5fa;
      --accent-fg: #0b1120;
      --accent-soft: rgba(96, 165, 250, 0.14);
      --shadow: 0 6px 24px rgba(0, 0, 0, 0.35);
    }}
    @media (prefers-color-scheme: dark) {{
      :root:not([data-theme="light"]) {{
        --bg: #0b1120;
        --surface: #111827;
        --surface-inset: rgba(148, 163, 184, 0.08);
        --text: #f8fafc;
        --muted: #94a3b8;
        --border: rgba(148, 163, 184, 0.18);
        --border-subtle: rgba(148, 163, 184, 0.12);
        --accent: #60a5fa;
        --accent-fg: #0b1120;
        --accent-soft: rgba(96, 165, 250, 0.14);
        --shadow: 0 6px 24px rgba(0, 0, 0, 0.35);
      }}
    }}
    * {{ box-sizing: border-box; }}
    body {{
      margin: 0;
      background: var(--bg);
      color: var(--text);
      font-family: "IBM Plex Sans", -apple-system, BlinkMacSystemFont, "Segoe UI", sans-serif;
      line-height: 1.5;
    }}
    :focus-visible {{
      outline: 2px solid var(--accent);
      outline-offset: 2px;
    }}
    .wrap {{
      max-width: 1240px;
      margin: 0 auto;
      padding: 36px 20px 64px;
    }}
    .hub-header {{
      display: flex;
      justify-content: space-between;
      align-items: flex-start;
      gap: 16px;
      flex-wrap: wrap;
      margin-bottom: 24px;
    }}
    .eyebrow {{
      margin: 0 0 8px;
      font-family: "IBM Plex Mono", ui-monospace, monospace;
      font-size: 12px;
      font-weight: 600;
      letter-spacing: 0.08em;
      text-transform: uppercase;
      color: var(--accent);
    }}
    h1 {{
      margin: 0 0 10px;
      font-family: "Bricolage Grotesque", sans-serif;
      font-size: clamp(28px, 4vw, 44px);
      line-height: 1.08;
      letter-spacing: -0.02em;
    }}
    .lede {{
      margin: 0;
      max-width: 68ch;
      color: var(--muted);
      font-size: 16px;
    }}
    .theme-btn {{
      padding: 8px 14px;
      border-radius: 8px;
      border: 1px solid var(--border);
      background: var(--surface);
      color: var(--text);
      font-family: "IBM Plex Mono", monospace;
      font-size: 12px;
      font-weight: 600;
      cursor: pointer;
    }}
    .stats {{
      display: flex;
      gap: 12px;
      flex-wrap: wrap;
      margin: 20px 0 24px;
    }}
    .stat {{
      padding: 10px 14px;
      border-radius: 10px;
      border: 1px solid var(--border);
      background: var(--surface);
      font-family: "IBM Plex Mono", monospace;
      font-size: 12px;
      color: var(--muted);
    }}
    .stat strong {{
      color: var(--text);
      margin-right: 4px;
    }}
    .controls {{
      display: flex;
      gap: 12px;
      flex-wrap: wrap;
      align-items: center;
      margin-bottom: 14px;
    }}
    .search-wrap {{
      position: relative;
      flex: 1;
      min-width: 240px;
      display: flex;
      align-items: center;
    }}
    .search-icon {{
      position: absolute;
      left: 13px;
      width: 16px;
      height: 16px;
      color: var(--muted);
      pointer-events: none;
    }}
    .search-input {{
      width: 100%;
      padding: 10px 36px 10px 38px;
      border-radius: 10px;
      border: 1px solid var(--border);
      background: var(--surface);
      color: var(--text);
      font-family: inherit;
      font-size: 14px;
      transition: border-color 140ms ease, box-shadow 140ms ease;
    }}
    .search-input:focus {{
      border-color: var(--accent);
      box-shadow: 0 0 0 3px var(--accent-soft);
      outline: none;
    }}
    .search-input::-webkit-search-cancel-button {{
      -webkit-appearance: none;
      appearance: none;
    }}
    .search-clear-btn {{
      position: absolute;
      right: 8px;
      display: inline-flex;
      align-items: center;
      justify-content: center;
      width: 26px;
      height: 26px;
      padding: 0;
      border: none;
      border-radius: 6px;
      background: transparent;
      color: var(--muted);
      cursor: pointer;
      font-size: 16px;
      line-height: 1;
    }}
    .search-clear-btn:hover {{
      background: var(--surface-inset);
      color: var(--text);
    }}
    .search-clear-btn[hidden] {{ display: none; }}
    .cat-filters {{
      display: flex;
      gap: 6px;
      flex-wrap: wrap;
    }}
    .cat-btn {{
      padding: 7px 12px;
      border-radius: 999px;
      border: 1px solid var(--border);
      background: var(--surface);
      color: var(--muted);
      font-family: "IBM Plex Mono", monospace;
      font-size: 12px;
      font-weight: 500;
      cursor: pointer;
      transition: background-color 120ms ease, color 120ms ease, border-color 120ms ease;
    }}
    .cat-btn:hover {{
      color: var(--text);
      border-color: var(--accent);
    }}
    .cat-btn.is-active {{
      background: var(--accent);
      color: var(--accent-fg);
      border-color: var(--accent);
      font-weight: 600;
    }}
    .results-bar {{
      display: flex;
      align-items: center;
      justify-content: space-between;
      gap: 12px;
      flex-wrap: wrap;
      padding: 10px 0 12px;
      margin-bottom: 20px;
      border-bottom: 1px solid var(--border-subtle);
    }}
    .results-status {{
      margin: 0;
      font-family: "IBM Plex Mono", monospace;
      font-size: 12px;
      color: var(--muted);
    }}
    .clear-filters-btn {{
      padding: 2px 4px;
      border: none;
      border-radius: 4px;
      background: transparent;
      color: var(--accent);
      font-family: "IBM Plex Mono", monospace;
      font-size: 12px;
      font-weight: 600;
      cursor: pointer;
    }}
    .clear-filters-btn:hover {{
      text-decoration: underline;
    }}
    .clear-filters-btn[hidden] {{ display: none; }}
    .grid {{
      display: grid;
      grid-template-columns: repeat(auto-fill, minmax(310px, 1fr));
      gap: 16px;
    }}
    .grid[hidden] {{ display: none; }}
    .topic-card {{
      position: relative;
      display: flex;
      flex-direction: column;
      padding: 20px;
      border-radius: 14px;
      border: 1px solid var(--border);
      background: var(--surface);
      color: inherit;
      box-shadow: var(--shadow);
      transition: transform 140ms ease, border-color 140ms ease, box-shadow 140ms ease;
    }}
    .topic-card:hover {{
      transform: translateY(-2px);
      border-color: var(--accent);
    }}
    .topic-card[hidden] {{ display: none; }}
    .card-top {{
      display: flex;
      justify-content: space-between;
      align-items: center;
      margin-bottom: 10px;
    }}
    .card-cat {{
      font-family: "IBM Plex Mono", monospace;
      font-size: 11px;
      font-weight: 600;
      text-transform: uppercase;
      letter-spacing: 0.05em;
      color: var(--accent);
      background: var(--accent-soft);
      padding: 3px 8px;
      border-radius: 999px;
    }}
    .card-ver {{
      font-family: "IBM Plex Mono", monospace;
      font-size: 10px;
      color: var(--muted);
    }}
    .topic-card h2 {{
      margin: 0 0 8px;
      font-family: "Bricolage Grotesque", sans-serif;
      font-size: 20px;
      line-height: 1.2;
    }}
    .card-primary-link {{
      color: inherit;
      text-decoration: none;
    }}
    .card-primary-link::after {{
      content: "";
      position: absolute;
      inset: 0;
      z-index: 1;
      border-radius: 14px;
    }}
    .card-primary-link:focus-visible {{
      outline: none;
    }}
    .card-primary-link:focus-visible::after {{
      inset: -1px;
      border: 1px solid var(--accent);
      box-shadow: 0 0 0 3px var(--accent-soft);
    }}
    .card-desc {{
      margin: 0 0 16px;
      color: var(--muted);
      font-size: 13.5px;
      flex: 1;
    }}
    .card-matches {{
      position: relative;
      z-index: 2;
      margin: 0 0 16px;
      padding: 12px 14px;
      border-radius: 10px;
      border: 1px solid var(--border);
      background: var(--surface-inset);
    }}
    .card-matches[hidden] {{ display: none; }}
    .card-matches-label {{
      margin: 0 0 8px;
      font-family: "IBM Plex Mono", monospace;
      font-size: 10.5px;
      font-weight: 600;
      letter-spacing: 0.05em;
      text-transform: uppercase;
      color: var(--muted);
    }}
    .card-matches-list {{
      display: flex;
      flex-direction: column;
      gap: 6px;
    }}
    .chapter-match-link {{
      display: inline-flex;
      align-items: baseline;
      gap: 4px;
      font-family: "IBM Plex Mono", monospace;
      font-size: 12px;
      font-weight: 500;
      line-height: 1.4;
      color: var(--accent);
      text-decoration: none;
      border-radius: 4px;
    }}
    .chapter-match-link:hover {{
      text-decoration: underline;
    }}
    .card-matches-more {{
      margin: 8px 0 0;
      font-family: "IBM Plex Mono", monospace;
      font-size: 11px;
      color: var(--muted);
    }}
    .card-meta {{
      display: flex;
      align-items: center;
      gap: 8px;
      font-family: "IBM Plex Mono", monospace;
      font-size: 11.5px;
      color: var(--muted);
      padding-top: 12px;
      border-top: 1px solid var(--border);
    }}
    .card-arrow {{
      margin-left: auto;
      color: var(--accent);
      font-weight: 600;
    }}
    .empty-state {{
      padding: 40px 24px;
      border-radius: 14px;
      border: 1px dashed var(--border);
      background: var(--surface);
      text-align: center;
      box-shadow: var(--shadow);
    }}
    .empty-state[hidden] {{ display: none; }}
    .empty-state h2 {{
      margin: 0 0 8px;
      font-family: "Bricolage Grotesque", sans-serif;
      font-size: 22px;
      line-height: 1.2;
    }}
    .empty-state-message {{
      margin: 0 auto 20px;
      max-width: 56ch;
      color: var(--muted);
      font-size: 14px;
    }}
    .empty-suggestions-label {{
      margin: 0 0 10px;
      font-family: "IBM Plex Mono", monospace;
      font-size: 11px;
      font-weight: 600;
      letter-spacing: 0.05em;
      text-transform: uppercase;
      color: var(--muted);
    }}
    .empty-suggestions {{
      display: flex;
      justify-content: center;
      flex-wrap: wrap;
      gap: 8px;
      margin-bottom: 22px;
    }}
    .suggestion-btn {{
      padding: 6px 12px;
      border-radius: 999px;
      border: 1px solid var(--border);
      background: var(--surface-inset);
      color: var(--accent);
      font-family: "IBM Plex Mono", monospace;
      font-size: 12px;
      font-weight: 500;
      cursor: pointer;
      transition: background-color 120ms ease, border-color 120ms ease;
    }}
    .suggestion-btn:hover {{
      background: var(--accent-soft);
      border-color: var(--accent);
    }}
    .empty-reset-btn {{
      padding: 9px 18px;
      border-radius: 10px;
      border: 1px solid var(--accent);
      background: var(--accent);
      color: var(--accent-fg);
      font-family: "IBM Plex Mono", monospace;
      font-size: 12.5px;
      font-weight: 600;
      cursor: pointer;
      transition: opacity 120ms ease;
    }}
    .empty-reset-btn:hover {{
      opacity: 0.92;
    }}
    .hub-footer {{
      margin-top: 40px;
      padding-top: 20px;
      border-top: 1px solid var(--border);
      font-size: 13px;
      color: var(--muted);
      display: flex;
      justify-content: space-between;
      flex-wrap: wrap;
      gap: 8px;
    }}
    .hub-footer a {{ color: var(--accent); text-decoration: none; }}
  </style>
</head>
<body>
{nav_html}
  <main class="wrap">
    <header class="hub-header">
      <div>
        <p class="eyebrow">Centralized Interactive Curriculum</p>
        <h1>A2Z Field Guides</h1>
        <p class="lede">Ten static, interactive deep-dive guides unified under one shared template, asset layer, and navigation bar. Switch between topics from anywhere without losing context.</p>
      </div>
      <button id="hub-theme-toggle" class="theme-btn" type="button">Theme</button>
    </header>

    <section class="stats" aria-label="Curriculum statistics">
      <div class="stat"><strong>{len(topics)}</strong>Topics</div>
      <div class="stat"><strong>{total_chapters}</strong>Chapters</div>
      <div class="stat"><strong>{total_widgets}</strong>Interactive Figures</div>
      <div class="stat"><strong>1</strong>Shared Asset Tier (v2)</div>
    </section>

    <section class="controls" aria-label="Filter topics">
      <div class="search-wrap">
        <svg class="search-icon" viewBox="0 0 20 20" fill="none" aria-hidden="true">
          <circle cx="9" cy="9" r="6" stroke="currentColor" stroke-width="1.75"/>
          <path d="M13.5 13.5L17.5 17.5" stroke="currentColor" stroke-width="1.75" stroke-linecap="round"/>
        </svg>
        <input id="hub-search" class="search-input" type="search" aria-label="Search topics and chapters" placeholder="{html.escape(placeholder_text, quote=True)}" autocomplete="off">
        <button id="hub-search-clear" class="search-clear-btn" type="button" aria-label="Clear search" hidden>&times;</button>
      </div>
      <div class="cat-filters" role="group" aria-label="Category filter">
{chr(10).join(filter_btns)}
      </div>
    </section>

    <div class="results-bar">
      <p id="hub-results-status" class="results-status" role="status" aria-live="polite" aria-atomic="true">Showing {len(topics)} of {len(topics)} topics</p>
      <button id="hub-clear-filters" class="clear-filters-btn" type="button" hidden>Clear filters</button>
    </div>

    <section class="grid" id="topic-grid">
{chr(10).join(cards)}
    </section>

    <section id="empty-state" class="empty-state" aria-labelledby="empty-state-title" hidden>
      <h2 id="empty-state-title">No matching topics or chapters</h2>
      <p id="empty-state-message" class="empty-state-message">No guides matched your current filters.</p>
      <p class="empty-suggestions-label">Try a verified concept</p>
      <div class="empty-suggestions">
{chr(10).join(suggestion_btns)}
      </div>
      <button id="empty-clear-filters" class="empty-reset-btn" type="button">Clear Filters</button>
    </section>

    <footer class="hub-footer">
      <span>Generated from <code>topics.json</code> via <code>scripts/build_hub.py</code></span>
      <span><a href="https://github.com/deepshah08/a2z">github.com/deepshah08/a2z</a></span>
    </footer>
  </main>

  <script id="hub-chapter-index" type="application/json">{chapter_index_json}</script>
  <script>
    const root = document.documentElement;
    const tbtn = document.getElementById("hub-theme-toggle");
    const isDark = () => root.getAttribute("data-theme") === "dark" ||
      (!root.getAttribute("data-theme") && window.matchMedia("(prefers-color-scheme: dark)").matches);
    const syncBtn = () => {{ tbtn.textContent = isDark() ? "Light Mode" : "Dark Mode"; }};
    syncBtn();
    tbtn.addEventListener("click", () => {{
      const next = isDark() ? "light" : "dark";
      root.setAttribute("data-theme", next);
      localStorage.setItem("os-theme", next);
      syncBtn();
    }});

    const chapterIndexEl = document.getElementById("hub-chapter-index");
    const chapterIndex = chapterIndexEl ? JSON.parse(chapterIndexEl.textContent) : {{}};
    const search = document.getElementById("hub-search");
    const clearSearchBtn = document.getElementById("hub-search-clear");
    const clearFiltersBtn = document.getElementById("hub-clear-filters");
    const emptyClearBtn = document.getElementById("empty-clear-filters");
    const resultsStatus = document.getElementById("hub-results-status");
    const topicGrid = document.getElementById("topic-grid");
    const emptyState = document.getElementById("empty-state");
    const emptyMessage = document.getElementById("empty-state-message");
    const cards = Array.from(document.querySelectorAll(".topic-card"));
    const buttons = Array.from(document.querySelectorAll(".cat-btn"));
    const suggestionButtons = Array.from(document.querySelectorAll(".suggestion-btn"));
    const totalTopics = cards.length;
    const MAX_CHAPTER_MATCHES = 3;
    let activeCat = "all";

    cards.forEach((c) => {{
      const chapters = chapterIndex[c.dataset.slug] || [];
      const chapterTerms = chapters.map((ch) => `${{ch[2]}} ${{ch[3] || ""}}`).join(" ").toLowerCase();
      c.dataset.search = `${{c.dataset.search || ""}} ${{chapterTerms}}`.trim();
    }});

    const syncCategoryButtons = () => {{
      buttons.forEach((btn) => {{
        const active = btn.dataset.cat === activeCat;
        btn.classList.toggle("is-active", active);
        btn.setAttribute("aria-pressed", active ? "true" : "false");
      }});
    }};

    const renderChapterMatches = (card, queryLower) => {{
      const box = card.querySelector(".card-matches");
      if (!box) return;
      box.textContent = "";
      if (!queryLower) {{
        box.hidden = true;
        return;
      }}
      const slug = card.dataset.slug;
      const chapters = chapterIndex[slug] || [];
      const matches = chapters.filter((ch) => {{
        const hay = `${{ch[2]}} ${{ch[3] || ""}} ch ${{ch[1]}}`.toLowerCase();
        return hay.includes(queryLower);
      }});
      if (matches.length === 0) {{
        box.hidden = true;
        return;
      }}

      const label = document.createElement("p");
      label.className = "card-matches-label";
      label.textContent = "Matching Chapters";
      box.appendChild(label);

      const list = document.createElement("div");
      list.className = "card-matches-list";
      matches.slice(0, MAX_CHAPTER_MATCHES).forEach((ch) => {{
        const link = document.createElement("a");
        link.className = "chapter-match-link";
        link.href = `topics/${{slug}}/index.html#${{ch[0]}}`;
        link.textContent = `Ch ${{ch[1]}} · ${{ch[2]}} →`;
        list.appendChild(link);
      }});
      box.appendChild(list);

      if (matches.length > MAX_CHAPTER_MATCHES) {{
        const more = document.createElement("p");
        more.className = "card-matches-more";
        more.textContent = `+${{matches.length - MAX_CHAPTER_MATCHES}} more`;
        box.appendChild(more);
      }}
      box.hidden = false;
    }};

    const applyFilter = () => {{
      const rawQ = search.value.trim();
      const q = rawQ.toLowerCase();
      let visibleCount = 0;

      cards.forEach((c) => {{
        const matchCat = activeCat === "all" || c.dataset.cat === activeCat;
        const matchQ = !q || c.dataset.search.includes(q);
        const visible = matchCat && matchQ;
        c.hidden = !visible;
        if (visible) {{
          visibleCount += 1;
          renderChapterMatches(c, q);
        }} else {{
          renderChapterMatches(c, "");
        }}
      }});

      clearSearchBtn.hidden = search.value.length === 0;
      clearFiltersBtn.hidden = !rawQ && activeCat === "all";

      let statusText = `Showing ${{visibleCount}} of ${{totalTopics}} topics`;
      if (rawQ) statusText += ` for "${{rawQ}}"`;
      if (activeCat !== "all") statusText += ` in ${{activeCat}}`;
      resultsStatus.textContent = statusText;

      const isEmpty = visibleCount === 0;
      topicGrid.hidden = isEmpty;
      emptyState.hidden = !isEmpty;
      if (isEmpty) {{
        if (rawQ && activeCat !== "all") {{
          emptyMessage.textContent = `No topics or chapters matched "${{rawQ}}" in ${{activeCat}}. Try another concept or reset your filters to view all ${{totalTopics}} guides.`;
        }} else if (rawQ) {{
          emptyMessage.textContent = `No topics or chapters matched "${{rawQ}}". Try one of the verified concepts below or clear filters to browse all ${{totalTopics}} guides.`;
        }} else {{
          emptyMessage.textContent = `No topics found in ${{activeCat}}. Reset your filters to browse all ${{totalTopics}} guides.`;
        }}
      }}
    }};

    const resetFilters = () => {{
      search.value = "";
      activeCat = "all";
      syncCategoryButtons();
      applyFilter();
      search.focus();
    }};

    search.addEventListener("input", applyFilter);
    clearSearchBtn.addEventListener("click", () => {{
      search.value = "";
      applyFilter();
      search.focus();
    }});
    clearFiltersBtn.addEventListener("click", resetFilters);
    emptyClearBtn.addEventListener("click", resetFilters);

    buttons.forEach((b) => {{
      b.addEventListener("click", () => {{
        activeCat = b.dataset.cat;
        syncCategoryButtons();
        applyFilter();
      }});
    }});

    suggestionButtons.forEach((btn) => {{
      btn.addEventListener("click", () => {{
        search.value = btn.dataset.query || "";
        activeCat = "all";
        syncCategoryButtons();
        applyFilter();
        search.focus();
      }});
    }});

    applyFilter();
  </script>
</body>
</html>
"""
    (ROOT / "index.html").write_text(page, encoding="utf-8")
    return chapter_index


def main() -> None:
    data = json.loads(MANIFEST_PATH.read_text(encoding="utf-8"))
    topics = data["topics"]
    validate_canvas_accessibility(topics)
    chapter_index = build_hub_index(topics)
    total_indexed = sum(len(v) for v in chapter_index.values())
    for t in topics:
        inject_topic_nav(t, topics)
    print(
        f"Built root index.html ({total_indexed} indexed chapters) and injected switcher navbars across {len(topics)} topics."
    )


if __name__ == "__main__":
    main()
