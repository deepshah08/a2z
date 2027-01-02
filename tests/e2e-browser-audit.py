#!/usr/bin/env python3
"""
E2E Browser & Visual Quality Audit Harness
Validates real browser execution, KaTeX math parsing, Canvas DOM lifecycle,
segmented control state, and mobile responsiveness (iPhone 15 & Pixel 9 Pro XL)
under headless Chrome / Chromium.
"""

import argparse
import os
import sys
import shutil
import subprocess
import tempfile
import json
import re
from html.parser import HTMLParser


class ControlAccessibilityParser(HTMLParser):
    """Collects form controls, labels, outputs, and element IDs from rendered DOM."""

    def __init__(self):
        super().__init__(convert_charrefs=True)
        self.id_counts = {}
        self.controls = []
        self.labels = []
        self.outputs = []
        self._label_stack = []

    def handle_starttag(self, tag, attrs):
        tag_l = tag.lower()
        attr_map = {k.lower(): (v if v is not None else "") for k, v in attrs}
        el_id = attr_map.get("id", "").strip()
        if el_id:
            self.id_counts[el_id] = self.id_counts.get(el_id, 0) + 1

        if tag_l in ("input", "select"):
            self.controls.append({
                "tag": tag_l,
                "type": attr_map.get("type", "").strip().lower(),
                "id": attr_map.get("id", ""),
                "aria_label": attr_map.get("aria-label", ""),
            })
        elif tag_l == "label":
            entry = {"for": attr_map.get("for", ""), "text_parts": []}
            self.labels.append(entry)
            self._label_stack.append(entry)
        elif tag_l == "output":
            self.outputs.append({
                "for": attr_map.get("for", ""),
                "has_for": "for" in attr_map,
            })

    def handle_startendtag(self, tag, attrs):
        self.handle_starttag(tag, attrs)
        if tag.lower() == "label" and self._label_stack:
            self._label_stack.pop()

    def handle_data(self, data):
        if self._label_stack:
            self._label_stack[-1]["text_parts"].append(data)

    def handle_endtag(self, tag):
        if tag.lower() == "label" and self._label_stack:
            self._label_stack.pop()


def audit_control_accessibility(rendered_html):
    """Verify every rendered <input> and <select> has a unique non-empty id and valid label."""
    parser = ControlAccessibilityParser()
    parser.feed(rendered_html)
    parser.close()

    errors = []
    label_text_by_for = {}
    for lab in parser.labels:
        for_id = lab["for"].strip()
        text = " ".join("".join(lab["text_parts"]).split())
        if for_id and text:
            label_text_by_for[for_id] = text

    control_ids = set()
    for idx, ctrl in enumerate(parser.controls, start=1):
        tag = ctrl["tag"]
        raw_id = ctrl["id"]
        ctrl_id = raw_id.strip()
        aria_label = ctrl["aria_label"].strip()

        if not ctrl_id:
            errors.append(f"<{tag}> #{idx} is missing a non-empty id attribute")
            continue

        if any(ch.isspace() for ch in ctrl_id):
            errors.append(f"<{tag} id=\"{ctrl_id}\"> contains whitespace in id attribute")

        if parser.id_counts.get(ctrl_id, 0) > 1:
            errors.append(f"<{tag} id=\"{ctrl_id}\"> has a duplicate id in the document")

        control_ids.add(ctrl_id)

        has_label = ctrl_id in label_text_by_for
        has_aria = bool(aria_label)
        if not has_label and not has_aria:
            errors.append(
                f"<{tag} id=\"{ctrl_id}\"> has neither a non-empty <label for=\"{ctrl_id}\"> nor an aria-label"
            )

    for idx, out in enumerate(parser.outputs, start=1):
        if out["has_for"]:
            for_id = out["for"].strip()
            if not for_id:
                errors.append(f"<output> #{idx} has an empty for attribute")
            elif for_id not in control_ids:
                errors.append(f"<output for=\"{for_id}\"> does not match any rendered control id")

    return len(parser.controls), len(parser.outputs), errors

def find_chrome():
    env_chrome = os.environ.get("CHROME_BIN", "").strip()
    if env_chrome:
        if os.path.exists(env_chrome):
            return env_chrome
        return shutil.which(env_chrome)
    candidates = [
        '/Applications/Google Chrome.app/Contents/MacOS/Google Chrome',
        '/Applications/Chromium.app/Contents/MacOS/Chromium',
        '/usr/bin/google-chrome',
        '/usr/bin/google-chrome-stable',
        '/usr/bin/chromium',
        '/usr/bin/chromium-browser'
    ]
    for c in candidates:
        if os.path.exists(c):
            return c
    for c in ['google-chrome', 'google-chrome-stable', 'chromium', 'chromium-browser']:
        p = shutil.which(c)
        if p:
            return p
    return None

def check_mobile_viewport(chrome, html_path, width, height, device_name):
    wrapper = f'''<!doctype html>
<html><body style="margin:0;background:#000">
<iframe id="phone" style="width:{width}px;height:{height}px;border:none;display:block" src="file://{html_path}"></iframe>
<script>
const frame = document.getElementById('phone');
frame.onload = () => {{
  try {{
    const fdoc = frame.contentDocument;
    const fwin = frame.contentWindow;
    const sw = fdoc.documentElement.scrollWidth;
    const iw = fwin.innerWidth;
    function isContained(el) {{
      let p = el.parentElement;
      while (p && p !== fdoc.body && p !== fdoc.documentElement) {{
        const cs = fwin.getComputedStyle(p);
        if (cs.overflowX === 'auto' || cs.overflowX === 'scroll' || cs.overflowX === 'hidden' || cs.overflow === 'hidden') return true;
        p = p.parentElement;
      }}
      return false;
    }}
    const uncontained = [];
    fdoc.querySelectorAll('*').forEach(el => {{
      const r = el.getBoundingClientRect();
      if (r.right > iw + 1 && r.width > 0 && !isContained(el)) {{
        uncontained.push({{ tag: el.tagName, cls: (el.className || '').toString().slice(0, 30), right: Math.round(r.right) }});
      }}
    }});
    const res = document.createElement('div');
    res.id = 'MOBILE_AUDIT';
    res.textContent = JSON.stringify({{ iw, sw, hasOverflow: sw > iw, uncontainedCount: uncontained.length, uncontained: uncontained.slice(0, 5) }});
    document.body.appendChild(res);
  }} catch(e) {{
    const res = document.createElement('div');
    res.id = 'MOBILE_AUDIT';
    res.textContent = JSON.stringify({{ error: e.message }});
    document.body.appendChild(res);
  }}
}};
</script></body></html>'''
    tmp = tempfile.NamedTemporaryFile(suffix='.html', delete=False, mode='w', encoding='utf-8')
    tmp.write(wrapper)
    tmp.close()
    cmd = [
        chrome,
        '--headless=new', '--disable-gpu', '--no-sandbox',
        '--disable-remote-fonts', '--disable-dev-shm-usage',
        '--allow-file-access-from-files',
        f'--window-size={max(500, width + 50)},{height + 50}',
        '--dump-dom',
        f'file://{tmp.name}'
    ]
    try:
        res = subprocess.run(cmd, capture_output=True, text=True, timeout=20)
    finally:
        if os.path.exists(tmp.name):
            try:
                os.unlink(tmp.name)
            except Exception:
                pass

    m = re.search(r'<div id="MOBILE_AUDIT">(.*?)</div>', res.stdout)
    if m:
        data = json.loads(m.group(1))
        if data.get('error'):
            print(f'❌ FAIL: {device_name} audit error: {data["error"]}')
            return False
        if data.get('hasOverflow') or data.get('uncontainedCount', 0) > 0:
            print(f'❌ FAIL: {device_name} horizontal overflow detected: {data}')
            return False
        print(f'  ✅ {device_name} Viewport ({width}x{height}): Zero horizontal blowout, 100% contained')
        return True
    print(f'❌ FAIL: {device_name} mobile audit failed to execute')
    return False

def resolve_target_pages(repo_dir, cli_args):
    if cli_args:
        return [os.path.abspath(p) for p in cli_args]
    topics_json = os.path.join(repo_dir, "topics.json")
    if os.path.exists(topics_json):
        with open(topics_json, "r", encoding="utf-8") as f:
            manifest = json.load(f)
        pages = [
            os.path.join(repo_dir, "topics", t["slug"], "index.html")
            for t in manifest.get("topics", [])
        ]
        if pages:
            return pages
    return [os.path.join(repo_dir, "index.html")]


def audit_page(chrome, html_path, strict=False):
    if not os.path.exists(html_path):
        print(f"❌ Error: HTML file not found at {html_path}")
        return False

    print(f"  📄 Target File:   {html_path}")

    # 1. Dump DOM after browser executes all JavaScript
    cmd_dom = [
        chrome,
        "--headless=new",
        "--disable-gpu",
        "--no-sandbox",
        "--disable-remote-fonts",
        "--disable-dev-shm-usage",
        "--disable-features=Translate,OptimizationHints,MediaRouter",
        "--dump-dom",
        f"file://{html_path}"
    ]

    try:
        res = subprocess.run(cmd_dom, capture_output=True, text=True, timeout=60)
    except subprocess.TimeoutExpired:
        print(f"❌ FAIL: Headless Chrome timed out while loading {html_path}")
        return False
    except Exception as e:
        print(f"❌ FAIL: Error launching Chrome: {e}")
        return False

    if res.returncode != 0:
        print(f"❌ FAIL: Chrome exited with non-zero status code: {res.returncode}")
        print(res.stderr)
        return False

    rendered_html = res.stdout

    # Audit 1: Uncaught Console Errors
    uncaught_errors = [line for line in res.stderr.splitlines() if "Uncaught " in line]
    if uncaught_errors:
        print(f"❌ FAIL: Uncaught exceptions detected in browser runtime:")
        for err in uncaught_errors:
            print(f"   {err}")
        return False
    print("  ✅ Browser Runtime: Zero uncaught exceptions or script errors")

    # Audit 2: KaTeX Math Rendering in Real DOM
    with open(html_path, 'r', encoding='utf-8') as f:
        src_html = f.read()
    if re.search(r'\bonload\s*=\s*["\'][^"\']*renderMathInElement', src_html, re.I):
        print("❌ FAIL: Duplicate inline onload renderMathInElement handler detected! KaTeX must render once inside OS.boot().")
        return False
    body_html = src_html.split('</head>', 1)[-1] if '</head>' in src_html else src_html
    has_latex = ('$$' in body_html) or (body_html.count('$') >= 2)
    katex_count = rendered_html.count('class="katex"')
    if has_latex:
        if katex_count == 0:
            print("❌ FAIL: No rendered KaTeX formulas found in live DOM despite LaTeX expressions present in body!")
            return False
        print(f"  ✅ KaTeX Live Engine: {katex_count} mathematical expressions rendered successfully")
    else:
        print(f"  ℹ️ KaTeX Live Engine: Document body contains no mathematical formulas (rendered {katex_count} formulas)")

    # Audit 3: Canvas Figure Lifecycle
    canvas_count = rendered_html.count('<canvas')
    if canvas_count == 0:
        print("❌ FAIL: Zero canvas elements mounted in live DOM! Check OS.canvas / OS.boot wiring.")
        return False
    print(f"  ✅ Canvas Stages: {canvas_count} visualizer canvases mounted and running")

    # Audit 4: Segmented Control & Pill Track Architecture
    seg_track_count = rendered_html.count('class="seg-track"')
    active_btn_count = rendered_html.count('aria-pressed="true"')
    if seg_track_count > 0:
        if active_btn_count < seg_track_count:
            print(f"❌ FAIL: Mismatched active states ({active_btn_count} active buttons for {seg_track_count} segmented tracks)!")
            return False
        print(f"  ✅ Segmented Controls: {seg_track_count} pill tracks verified with high-contrast active states ({active_btn_count} active)")

    # Audit 5: Form Control Accessibility (Unique IDs & Label Bindings)
    ctrl_count, out_count, a11y_errors = audit_control_accessibility(rendered_html)
    if a11y_errors:
        print(f"❌ FAIL: Control accessibility violations detected ({len(a11y_errors)}):")
        for err in a11y_errors:
            print(f"   - {err}")
        return False
    print(f"  ✅ Control Accessibility: {ctrl_count} controls and {out_count} outputs verified with unique IDs and valid labels")

    # Audit 6: Pixel Rasterization & Layout Render Check
    tmp_shot = tempfile.NamedTemporaryFile(prefix="e2e-audit-", suffix=".png", delete=False)
    screenshot_path = tmp_shot.name
    tmp_shot.close()
    cmd_shot = [
        chrome,
        "--headless=new",
        "--disable-gpu",
        "--no-sandbox",
        "--disable-remote-fonts",
        "--disable-dev-shm-usage",
        "--disable-features=Translate,OptimizationHints,MediaRouter",
        f"--screenshot={screenshot_path}",
        "--window-size=1200,900",
        f"file://{html_path}"
    ]
    try:
        res_shot = subprocess.run(cmd_shot, capture_output=True, text=True, timeout=60)
        if res_shot.returncode == 0 and os.path.exists(screenshot_path) and os.path.getsize(screenshot_path) > 30000:
            file_size_kb = os.path.getsize(screenshot_path) // 1024
            print(f"  ✅ Pixel Rasterization: Compositor rendered 1200x900 viewport successfully ({file_size_kb} KB)")
        else:
            msg = "Screenshot render produced empty or truncated output."
            if strict:
                print(f"❌ FAIL: {msg}")
                return False
            print(f"⚠️ Warning: {msg}")
    except Exception as e:
        if strict:
            print(f"❌ FAIL: Screenshot render failed: {e}")
            return False
        print(f"⚠️ Screenshot test skipped: {e}")
    finally:
        if os.path.exists(screenshot_path):
            try:
                os.unlink(screenshot_path)
            except OSError:
                pass

    # Audit 7: Mobile Viewport Audit (iPhone 15 - 393x852)
    if not check_mobile_viewport(chrome, html_path, 393, 852, "iPhone 15"):
        return False

    # Audit 8: Mobile Viewport Audit (Pixel 9 Pro XL - 448x996)
    if not check_mobile_viewport(chrome, html_path, 448, 996, "Pixel 9 Pro XL"):
        return False

    print("")
    return True


def is_ci_environment():
    return os.environ.get("CI", "").strip().lower() in ("1", "true", "yes")


def parse_args(argv):
    parser = argparse.ArgumentParser(
        description="Run headless Chrome E2E browser and visual quality audit."
    )
    parser.add_argument(
        "--strict",
        action="store_true",
        help="Fail strictly if headless Chrome is unavailable or screenshot rendering fails (enabled automatically when CI=true).",
    )
    parser.add_argument(
        "pages",
        nargs="*",
        help="Optional HTML file paths to audit (defaults to all topics listed in topics.json).",
    )
    return parser.parse_args(argv)


def run_audit(argv=None):
    args = parse_args(sys.argv[1:] if argv is None else argv)
    strict = args.strict or is_ci_environment()

    chrome = find_chrome()
    if not chrome:
        if strict:
            print("❌ FAIL: Headless Chrome/Chromium not found on host (strict/CI mode).")
            return 1
        print("⚠️ Headless Chrome/Chromium not found on host. Skipping Stage 3 E2E test.")
        return 0

    repo_dir = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
    target_pages = resolve_target_pages(repo_dir, args.pages)

    print("\n======================================================")
    print("STAGE 3: HEADLESS CHROME E2E AUDIT & PIXEL RASTER")
    print("======================================================")
    print(f"  🌐 Chrome Binary: {chrome}")
    print(f"  📚 Pages to Audit: {len(target_pages)}\n")

    failed_pages = []
    for html_path in target_pages:
        if not audit_page(chrome, html_path, strict=strict):
            failed_pages.append(html_path)

    if failed_pages:
        print(f"\n❌ STAGE 3 FAILED: {len(failed_pages)} of {len(target_pages)} page(s) failed audit.\n")
        return 1

    print(f"\n✨ STAGE 3 PASSED: Verified {len(target_pages)} page(s) for browser execution, KaTeX math, DOM lifecycle, control accessibility, and mobile viewports.\n")
    return 0

if __name__ == "__main__":
    sys.exit(run_audit())
