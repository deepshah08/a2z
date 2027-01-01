#!/usr/bin/env python3
"""Generate unified A2Z Hub index.html and inject shared switcher navbars into all topics."""

from __future__ import annotations

import html
import json
import pathlib
import re

ROOT = pathlib.Path(__file__).resolve().parent.parent
MANIFEST_PATH = ROOT / "topics.json"

NAV_START = "<!-- A2Z-HUB-NAV:START -->"
NAV_END = "<!-- A2Z-HUB-NAV:END -->"
CSS_MARKER = "<!-- A2Z-HUB-CSS -->"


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
        f"{NAV_END}"
    )


def inject_topic_nav(topic: dict, topics: list[dict]) -> None:
    """Idempotently inject hub-nav.css and topic switcher navbar into topics/<slug>/index.html."""
    idx_path = ROOT / "topics" / topic["slug"] / "index.html"
    content = idx_path.read_text(encoding="utf-8")

    # 1. Ensure shared/hub-nav.css link in <head>
    css_tag = f'{CSS_MARKER}\n  <link rel="stylesheet" href="../../shared/hub-nav.css">'
    if CSS_MARKER in content:
        content = re.sub(
            rf"{re.escape(CSS_MARKER)}\s*<link[^>]*hub-nav\.css[^>]*>",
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


def build_hub_index(topics: list[dict]) -> None:
    """Generate the centralized root index.html landing page."""
    categories = []
    for t in topics:
        if t["category"] not in categories:
            categories.append(t["category"])

    total_chapters = sum(t.get("chapters", 0) for t in topics)
    total_widgets = sum(t.get("vizWidgets", 0) for t in topics)

    filter_btns = [
        '      <button class="cat-btn is-active" data-cat="all" type="button">All Topics</button>'
    ]
    for cat in categories:
        esc = html.escape(cat)
        filter_btns.append(
            f'      <button class="cat-btn" data-cat="{esc}" type="button">{esc}</button>'
        )

    cards = []
    for t in topics:
        slug = t["slug"]
        cat = html.escape(t["category"])
        title = html.escape(t["title"])
        short_title = html.escape(t["shortTitle"])
        desc = html.escape(t["description"])
        ver = html.escape(t["styleVersion"].upper())
        ch = t.get("chapters", 0)
        vz = t.get("vizWidgets", 0)
        search_text = f"{short_title} {title} {desc} {cat}".lower()
        cards.append(
            f'    <a class="topic-card" href="topics/{slug}/index.html" '
            f'data-cat="{cat}" data-search="{search_text}">\n'
            f'      <div class="card-top">\n'
            f'        <span class="card-cat">{cat}</span>\n'
            f'        <span class="card-ver">{ver}</span>\n'
            f"      </div>\n"
            f"      <h2>{title}</h2>\n"
            f'      <p class="card-desc">{desc}</p>\n'
            f'      <div class="card-meta">\n'
            f"        <span>{ch} chapters</span>\n"
            f"        <span>&middot;</span>\n"
            f"        <span>{vz} interactive figures</span>\n"
            f'        <span class="card-arrow" aria-hidden="true">Open &rarr;</span>\n'
            f"      </div>\n"
            f"    </a>"
        )

    nav_html = render_nav(topics, active_slug=None, root_prefix="")
    meta_desc = (
        "Unified interactive engineering and quantitative field guides: Computer Architecture, "
        "OS, Performance, Networks, GC, Storage, Erasure Coding, Distributed Systems, "
        "System Design, and CFA L2 Quants."
    )
    fonts_url = (
        "https://fonts.googleapis.com/css2?"
        "family=Bricolage+Grotesque:opsz,wght@12..96,600..800"
        "&family=IBM+Plex+Mono:wght@400;500;600"
        "&family=IBM+Plex+Sans:wght@400;500;600;700&display=swap"
    )
    hub_lede = (
        "Ten static, interactive deep-dive guides unified under one shared template, asset "
        "layer, and navigation bar. Switch between topics from anywhere without losing context."
    )
    search_input = (
        '<input id="hub-search" class="search-input" type="search" '
        'placeholder="Search topics, concepts '
        '(e.g. Raft, TLB, ZGC, Reed-Solomon, ARIMA)..." '
        'autocomplete="off">'
    )
    dark_media_check = 'window.matchMedia("(prefers-color-scheme: dark)").matches'

    page = f"""<!doctype html>
<html lang="en">
<head>
  <meta charset="utf-8">
  <meta name="viewport" content="width=device-width, initial-scale=1, viewport-fit=cover">
  <title>A2Z Field Guides — Centralized Interactive Learning Hub</title>
  <meta name="description" content="{meta_desc}">
  <link rel="preconnect" href="https://fonts.googleapis.com">
  <link rel="preconnect" href="https://fonts.gstatic.com" crossorigin>
  <link href="{fonts_url}" rel="stylesheet">
  <link rel="stylesheet" href="shared/hub-nav.css">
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
      --text: #0f172a;
      --muted: #475569;
      --border: rgba(15, 23, 42, 0.12);
      --accent: #2563eb;
      --accent-soft: rgba(37, 99, 235, 0.1);
      --shadow: 0 4px 18px rgba(15, 23, 42, 0.05);
    }}
    :root[data-theme="dark"] {{
      --bg: #0b1120;
      --surface: #111827;
      --text: #f8fafc;
      --muted: #94a3b8;
      --border: rgba(148, 163, 184, 0.18);
      --accent: #60a5fa;
      --accent-soft: rgba(96, 165, 250, 0.14);
      --shadow: 0 6px 24px rgba(0, 0, 0, 0.35);
    }}
    @media (prefers-color-scheme: dark) {{
      :root:not([data-theme="light"]) {{
        --bg: #0b1120;
        --surface: #111827;
        --text: #f8fafc;
        --muted: #94a3b8;
        --border: rgba(148, 163, 184, 0.18);
        --accent: #60a5fa;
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
      margin-bottom: 24px;
    }}
    .search-input {{
      flex: 1;
      min-width: 240px;
      padding: 10px 14px;
      border-radius: 10px;
      border: 1px solid var(--border);
      background: var(--surface);
      color: var(--text);
      font-size: 14px;
    }}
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
      font-size: 12px;
      font-weight: 500;
      cursor: pointer;
    }}
    .cat-btn.is-active {{
      background: var(--accent);
      color: #fff;
      border-color: var(--accent);
    }}
    .grid {{
      display: grid;
      grid-template-columns: repeat(auto-fill, minmax(310px, 1fr));
      gap: 16px;
    }}
    .topic-card {{
      display: flex;
      flex-direction: column;
      padding: 20px;
      border-radius: 14px;
      border: 1px solid var(--border);
      background: var(--surface);
      color: inherit;
      text-decoration: none;
      box-shadow: var(--shadow);
      transition: transform 140ms ease, border-color 140ms ease;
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
    .card-desc {{
      margin: 0 0 16px;
      color: var(--muted);
      font-size: 13.5px;
      flex: 1;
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
        <p class="lede">{hub_lede}</p>
      </div>
      <button id="hub-theme-toggle" class="theme-btn" type="button">Theme</button>
    </header>

    <section class="stats" aria-label="Curriculum statistics">
      <div class="stat"><strong>{len(topics)}</strong>Topics</div>
      <div class="stat"><strong>{total_chapters}</strong>Chapters</div>
      <div class="stat"><strong>{total_widgets}</strong>Interactive Figures</div>
      <div class="stat"><strong>2</strong>Shared Asset Tiers (v1 &amp; v2)</div>
    </section>

    <section class="controls" aria-label="Filter topics">
      {search_input}
      <div class="cat-filters" role="group" aria-label="Category filter">
{chr(10).join(filter_btns)}
      </div>
    </section>

    <section class="grid" id="topic-grid">
{chr(10).join(cards)}
    </section>

    <footer class="hub-footer">
      <span>Generated from <code>topics.json</code> via <code>scripts/build_hub.py</code></span>
      <span><a href="https://github.com/deepshah08/a2z">github.com/deepshah08/a2z</a></span>
    </footer>
  </main>

  <script>
    const root = document.documentElement;
    const tbtn = document.getElementById("hub-theme-toggle");
    const isDark = () => root.getAttribute("data-theme") === "dark" ||
      (!root.getAttribute("data-theme") && {dark_media_check});
    const syncBtn = () => {{ tbtn.textContent = isDark() ? "Light Mode" : "Dark Mode"; }};
    syncBtn();
    tbtn.addEventListener("click", () => {{
      const next = isDark() ? "light" : "dark";
      root.setAttribute("data-theme", next);
      localStorage.setItem("os-theme", next);
      syncBtn();
    }});

    const search = document.getElementById("hub-search");
    const cards = Array.from(document.querySelectorAll(".topic-card"));
    const buttons = Array.from(document.querySelectorAll(".cat-btn"));
    let activeCat = "all";

    const applyFilter = () => {{
      const q = search.value.trim().toLowerCase();
      cards.forEach((c) => {{
        const matchCat = activeCat === "all" || c.dataset.cat === activeCat;
        const matchQ = !q || c.dataset.search.includes(q);
        c.hidden = !(matchCat && matchQ);
      }});
    }};
    search.addEventListener("input", applyFilter);
    buttons.forEach((b) => {{
      b.addEventListener("click", () => {{
        activeCat = b.dataset.cat;
        buttons.forEach((x) => x.classList.toggle("is-active", x === b));
        applyFilter();
      }});
    }});
  </script>
</body>
</html>
"""
    (ROOT / "index.html").write_text(page, encoding="utf-8")


def main() -> None:
    data = json.loads(MANIFEST_PATH.read_text(encoding="utf-8"))
    topics = data["topics"]
    build_hub_index(topics)
    for t in topics:
        inject_topic_nav(t, topics)
    print(f"Built root index.html and injected switcher navbars across {len(topics)} topics.")


if __name__ == "__main__":
    main()
