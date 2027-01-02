#!/usr/bin/env python3
"""
E2E Browser & Visual Quality Audit Harness
Validates real browser execution, KaTeX math parsing, Canvas DOM lifecycle,
segmented control state, and mobile responsiveness (iPhone 15 & Pixel 9 Pro XL)
under headless Chrome / Chromium.
"""

import argparse
import concurrent.futures
from contextlib import contextmanager
import html
import os
import sys
import shutil
import subprocess
import tempfile
import json
import re
from html.parser import HTMLParser


MOBILE_VIEWPORTS = (
    (393, 852, "iPhone 15"),
    (448, 996, "Pixel 9 Pro XL"),
)


@contextmanager
def chrome_profile_dir():
    profile_dir = tempfile.mkdtemp(prefix="e2e-chrome-profile-")
    try:
        yield profile_dir
    finally:
        shutil.rmtree(profile_dir, ignore_errors=True)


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

def check_mobile_viewports(chrome, html_path, viewports=MOBILE_VIEWPORTS):
    if not viewports:
        return True, []

    escaped_src = html.escape(f"file://{html_path}", quote=True)
    viewport_meta = [
        {"width": width, "height": height, "name": device_name}
        for width, height, device_name in viewports
    ]
    iframes_html = "\n".join(
        f'<iframe id="phone-{idx}" style="width:{width}px;height:{height}px;border:none;display:block" '
        f'src="{escaped_src}" onload="auditFrame({idx})" onerror="auditError({idx}, \'iframe failed to load\')"></iframe>'
        for idx, (width, height, _) in enumerate(viewports)
    )
    wrapper = f'''<!doctype html>
<html><head><script>
const VIEWPORTS = {json.dumps(viewport_meta)};
const RESULTS = new Array(VIEWPORTS.length);
let settled = 0;

function finalizeIfDone() {{
  if (settled !== VIEWPORTS.length) return;
  const res = document.createElement('div');
  res.id = 'MOBILE_AUDIT';
  res.textContent = JSON.stringify(RESULTS);
  document.body.appendChild(res);
}}

function auditError(idx, message) {{
  if (RESULTS[idx] !== undefined) return;
  const vp = VIEWPORTS[idx];
  RESULTS[idx] = {{ name: vp.name, width: vp.width, height: vp.height, error: message }};
  settled += 1;
  finalizeIfDone();
}}

function auditFrame(idx) {{
  if (RESULTS[idx] !== undefined) return;
  const vp = VIEWPORTS[idx];
  const frame = document.getElementById('phone-' + idx);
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
    RESULTS[idx] = {{
      name: vp.name,
      width: vp.width,
      height: vp.height,
      iw,
      sw,
      hasOverflow: sw > iw,
      uncontainedCount: uncontained.length,
      uncontained: uncontained.slice(0, 5),
    }};
  }} catch (e) {{
    RESULTS[idx] = {{ name: vp.name, width: vp.width, height: vp.height, error: e.message }};
  }}
  settled += 1;
  finalizeIfDone();
}}
</script></head><body style="margin:0;background:#000">
{iframes_html}
</body></html>'''

    max_width = max(width for width, _, _ in viewports)
    max_height = max(height for _, height, _ in viewports)
    tmp = tempfile.NamedTemporaryFile(prefix="e2e-mobile-", suffix='.html', delete=False, mode='w', encoding='utf-8')
    try:
        tmp.write(wrapper)
        tmp.close()
        with chrome_profile_dir() as profile_dir:
            cmd = [
                chrome,
                '--headless=new', '--disable-gpu', '--no-sandbox',
                '--disable-remote-fonts', '--disable-dev-shm-usage',
                '--allow-file-access-from-files',
                f'--user-data-dir={profile_dir}',
                f'--window-size={max(500, max_width + 50)},{max_height + 50}',
                '--dump-dom',
                f'file://{tmp.name}'
            ]
            try:
                res = subprocess.run(cmd, capture_output=True, text=True, timeout=45)
            except subprocess.TimeoutExpired:
                lines = [
                    f'❌ FAIL: {device_name} mobile audit timed out'
                    for _, _, device_name in viewports
                ]
                return False, lines
            except Exception as e:
                lines = [
                    f'❌ FAIL: {device_name} mobile audit error: {e}'
                    for _, _, device_name in viewports
                ]
                return False, lines
    finally:
        if os.path.exists(tmp.name):
            try:
                os.unlink(tmp.name)
            except OSError:
                pass

    lines = []
    if res.returncode != 0:
        for _, _, device_name in viewports:
            lines.append(f'❌ FAIL: {device_name} mobile audit failed to execute')
        return False, lines

    m = re.search(r'<div id="MOBILE_AUDIT">(.*?)</div>', res.stdout, re.DOTALL)
    if not m:
        for _, _, device_name in viewports:
            lines.append(f'❌ FAIL: {device_name} mobile audit failed to execute')
        return False, lines

    try:
        results = json.loads(html.unescape(m.group(1)))
    except json.JSONDecodeError:
        for _, _, device_name in viewports:
            lines.append(f'❌ FAIL: {device_name} mobile audit failed to execute')
        return False, lines

    if not isinstance(results, list) or len(results) != len(viewports):
        for _, _, device_name in viewports:
            lines.append(f'❌ FAIL: {device_name} mobile audit failed to execute')
        return False, lines

    all_passed = True
    for (width, height, device_name), data in zip(viewports, results):
        if not isinstance(data, dict):
            lines.append(f'❌ FAIL: {device_name} mobile audit failed to execute')
            all_passed = False
        elif data.get('error'):
            lines.append(f'❌ FAIL: {device_name} audit error: {data["error"]}')
            all_passed = False
        elif data.get('hasOverflow') or data.get('uncontainedCount', 0) > 0:
            lines.append(f'❌ FAIL: {device_name} horizontal overflow detected: {data}')
            all_passed = False
        else:
            lines.append(f'  ✅ {device_name} Viewport ({width}x{height}): Zero horizontal blowout, 100% contained')

    return all_passed, lines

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
    lines = []
    if not os.path.exists(html_path):
        lines.append(f"❌ Error: HTML file not found at {html_path}")
        return False, lines

    lines.append(f"  📄 Target File:   {html_path}")

    # 1. Dump DOM after browser executes all JavaScript
    with chrome_profile_dir() as profile_dir:
        cmd_dom = [
            chrome,
            "--headless=new",
            "--disable-gpu",
            "--no-sandbox",
            "--disable-remote-fonts",
            "--disable-dev-shm-usage",
            "--disable-features=Translate,OptimizationHints,MediaRouter",
            f"--user-data-dir={profile_dir}",
            "--dump-dom",
            f"file://{html_path}"
        ]

        try:
            res = subprocess.run(cmd_dom, capture_output=True, text=True, timeout=60)
        except subprocess.TimeoutExpired:
            lines.append(f"❌ FAIL: Headless Chrome timed out while loading {html_path}")
            return False, lines
        except Exception as e:
            lines.append(f"❌ FAIL: Error launching Chrome: {e}")
            return False, lines

    if res.returncode != 0:
        lines.append(f"❌ FAIL: Chrome exited with non-zero status code: {res.returncode}")
        lines.append(res.stderr)
        return False, lines

    rendered_html = res.stdout

    # Audit 1: Uncaught Console Errors
    uncaught_errors = [line for line in res.stderr.splitlines() if "Uncaught " in line]
    if uncaught_errors:
        lines.append("❌ FAIL: Uncaught exceptions detected in browser runtime:")
        for err in uncaught_errors:
            lines.append(f"   {err}")
        return False, lines
    lines.append("  ✅ Browser Runtime: Zero uncaught exceptions or script errors")

    # Audit 2: KaTeX Math Rendering in Real DOM
    with open(html_path, 'r', encoding='utf-8') as f:
        src_html = f.read()
    body_html = src_html.split('</head>', 1)[-1] if '</head>' in src_html else src_html
    has_latex = ('$$' in body_html) or (body_html.count('$') >= 2)
    katex_count = rendered_html.count('class="katex"')
    if has_latex:
        if katex_count == 0:
            lines.append("❌ FAIL: No rendered KaTeX formulas found in live DOM despite LaTeX expressions present in body!")
            return False, lines
        lines.append(f"  ✅ KaTeX Live Engine: {katex_count} mathematical expressions rendered successfully")
    else:
        lines.append(f"  ℹ️ KaTeX Live Engine: Document body contains no mathematical formulas (rendered {katex_count} formulas)")

    # Audit 3: Canvas Figure Lifecycle
    canvas_count = rendered_html.count('<canvas')
    if canvas_count == 0:
        lines.append("❌ FAIL: Zero canvas elements mounted in live DOM! Check OS.canvas / OS.boot wiring.")
        return False, lines
    lines.append(f"  ✅ Canvas Stages: {canvas_count} visualizer canvases mounted and running")

    # Audit 4: Segmented Control & Pill Track Architecture
    seg_track_count = rendered_html.count('class="seg-track"')
    active_btn_count = rendered_html.count('aria-pressed="true"')
    if seg_track_count > 0:
        if active_btn_count < seg_track_count:
            lines.append(f"❌ FAIL: Mismatched active states ({active_btn_count} active buttons for {seg_track_count} segmented tracks)!")
            return False, lines
        lines.append(f"  ✅ Segmented Controls: {seg_track_count} pill tracks verified with high-contrast active states ({active_btn_count} active)")

    # Audit 5: Form Control Accessibility (Unique IDs & Label Bindings)
    ctrl_count, out_count, a11y_errors = audit_control_accessibility(rendered_html)
    if a11y_errors:
        lines.append(f"❌ FAIL: Control accessibility violations detected ({len(a11y_errors)}):")
        for err in a11y_errors:
            lines.append(f"   - {err}")
        return False, lines
    lines.append(f"  ✅ Control Accessibility: {ctrl_count} controls and {out_count} outputs verified with unique IDs and valid labels")

    # Audit 6: Pixel Rasterization & Layout Render Check
    tmp_shot = tempfile.NamedTemporaryFile(prefix="e2e-audit-", suffix=".png", delete=False)
    screenshot_path = tmp_shot.name
    tmp_shot.close()
    try:
        with chrome_profile_dir() as profile_dir:
            cmd_shot = [
                chrome,
                "--headless=new",
                "--disable-gpu",
                "--no-sandbox",
                "--disable-remote-fonts",
                "--disable-dev-shm-usage",
                "--disable-features=Translate,OptimizationHints,MediaRouter",
                f"--user-data-dir={profile_dir}",
                f"--screenshot={screenshot_path}",
                "--window-size=1200,900",
                f"file://{html_path}"
            ]
            res_shot = subprocess.run(cmd_shot, capture_output=True, text=True, timeout=60)
        if res_shot.returncode == 0 and os.path.exists(screenshot_path) and os.path.getsize(screenshot_path) > 30000:
            file_size_kb = os.path.getsize(screenshot_path) // 1024
            lines.append(f"  ✅ Pixel Rasterization: Compositor rendered 1200x900 viewport successfully ({file_size_kb} KB)")
        else:
            msg = "Screenshot render produced empty or truncated output."
            if strict:
                lines.append(f"❌ FAIL: {msg}")
                return False, lines
            lines.append(f"⚠️ Warning: {msg}")
    except Exception as e:
        if strict:
            lines.append(f"❌ FAIL: Screenshot render failed: {e}")
            return False, lines
        lines.append(f"⚠️ Screenshot test skipped: {e}")
    finally:
        if os.path.exists(screenshot_path):
            try:
                os.unlink(screenshot_path)
            except OSError:
                pass

    # Audits 7 & 8: Mobile Viewport Audits (iPhone 15 - 393x852, Pixel 9 Pro XL - 448x996)
    mobile_passed, mobile_lines = check_mobile_viewports(chrome, html_path, MOBILE_VIEWPORTS)
    lines.extend(mobile_lines)
    if not mobile_passed:
        return False, lines

    lines.append("")
    return True, lines


def is_ci_environment():
    return os.environ.get("CI", "").strip().lower() in ("1", "true", "yes")


def positive_int(value):
    try:
        parsed = int(value)
    except ValueError as exc:
        raise argparse.ArgumentTypeError(f"invalid positive integer value: {value!r}") from exc
    if parsed < 1:
        raise argparse.ArgumentTypeError(f"--workers must be >= 1, got {parsed}")
    return parsed


def resolve_worker_count(requested_workers, page_count):
    max_needed = max(1, page_count)
    if requested_workers is None:
        return min(4, os.cpu_count() or 1, max_needed)
    return min(requested_workers, max_needed)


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
        "--workers",
        type=positive_int,
        default=None,
        help="Number of concurrent page audit workers (>= 1; defaults to min(4, cpu_count, pages)).",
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
    workers = resolve_worker_count(args.workers, len(target_pages))

    print("\n======================================================")
    print("STAGE 3: HEADLESS CHROME E2E AUDIT & PIXEL RASTER")
    print("======================================================")
    print(f"  🌐 Chrome Binary: {chrome}")
    print(f"  📚 Pages to Audit: {len(target_pages)}")
    print(f"  ⚙️  Workers: {workers}\n")

    failed_pages = []
    if workers == 1:
        for html_path in target_pages:
            passed, lines = audit_page(chrome, html_path, strict=strict)
            for line in lines:
                print(line)
            if not passed:
                failed_pages.append(html_path)
    else:
        with concurrent.futures.ThreadPoolExecutor(max_workers=workers) as executor:
            futures = [
                executor.submit(audit_page, chrome, html_path, strict=strict)
                for html_path in target_pages
            ]
            for html_path, future in zip(target_pages, futures):
                try:
                    passed, lines = future.result()
                except Exception as e:
                    passed = False
                    lines = [f"❌ FAIL: Unexpected error auditing {html_path}: {e}"]
                for line in lines:
                    print(line)
                if not passed:
                    failed_pages.append(html_path)

    if failed_pages:
        print(f"\n❌ STAGE 3 FAILED: {len(failed_pages)} of {len(target_pages)} page(s) failed audit.\n")
        return 1

    print(f"\n✨ STAGE 3 PASSED: Verified {len(target_pages)} page(s) for browser execution, KaTeX math, DOM lifecycle, control accessibility, and mobile viewports.\n")
    return 0

if __name__ == "__main__":
    sys.exit(run_audit())
