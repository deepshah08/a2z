# AGENTS.md

Instructions for contributors and coding agents working in `deepshah08/a2z`.

## Repository Overview

- `topics.json` — Manifest listing all 10 interactive topic guides (`topics/<slug>/index.html`).
- `scripts/build_hub.py` — Deterministically generates root `index.html` (including the embedded chapter search index) and injects the unified switcher navbar into every `topics/<slug>/index.html`.
- `shared/v2/` — Shared styles and core runtime used by all topic guides.
- `.github/workflows/ci.yml` — Pull request and `main` branch CI workflow (`static-checks` and `browser-audit`).
- `.github/workflows/pages.yml` — `main` branch GitHub Pages verification and staged deployment workflow.

## Required Local Verification

Run the exact checks enforced by `.github/workflows/ci.yml` before opening or updating a pull request.

### 1. Static Checks (`static-checks` job)

Rebuild the hub and verify there is zero generated-file drift:

```bash
python3 scripts/build_hub.py
git diff --exit-code
```

Run the static hub integrity check:

```bash
python3 tests/verify_hub.py
```

Validate syntax across all JavaScript, Python, and JSON files:

```bash
find . -path './.git' -prune -o -path './_site' -prune -o -type f -name '*.js' -print0 \
  | xargs -0 -n1 node --check

find . -path './.git' -prune -o -path './_site' -prune -o -type f -name '*.py' -print0 \
  | PYTHONPYCACHEPREFIX="${TMPDIR:-/tmp}/pycache" xargs -0 python3 -m py_compile

python3 -c "import json, pathlib; files = sorted(p for p in pathlib.Path('.').rglob('*.json') if '.git' not in p.parts and '_site' not in p.parts); assert files, 'No JSON files found'; [json.loads(p.read_text(encoding='utf-8')) for p in files]; print(f'Validated {len(files)} JSON files')"
```

### 2. Headless Browser Audit (`browser-audit` job)

Audit all 10 topic guides listed in `topics.json` under headless Chrome (runtime errors, KaTeX rendering, canvas lifecycle, segmented controls, control accessibility, pixel rasterization, and mobile viewports):

```bash
python3 tests/e2e-browser-audit.py --strict
```

- `--strict` (or `CI=true`) fails with exit code `1` if headless Chrome/Chromium is unavailable or screenshot rasterization fails.
- To audit a single topic page during iteration, pass its path directly:
  ```bash
  python3 tests/e2e-browser-audit.py --strict topics/computer-architecture/index.html
  ```

Run the Playwright mobile TOC and scrollspy regression suite across both core variants (`shared/v1/core.js` and `shared/v2/core.js`):

```bash
python3 -m pip install -r tests/requirements.txt
python3 -m playwright install chromium
python3 tests/test_mobile_toc_and_scrollspy.py
```

### 3. Staged Pages Output Check (`.github/workflows/pages.yml`)

To locally verify the `_site/` staging step used by GitHub Pages deployment:

```bash
rm -rf _site && mkdir -p _site
cp index.html _site/index.html
cp -R shared _site/shared
cp -R topics _site/topics
python3 tests/verify_staged_site.py _site
rm -rf _site
```
