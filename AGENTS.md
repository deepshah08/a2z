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

Run the shared static verification script (hub build drift, hub integrity, and JavaScript, Python, and JSON syntax validation):

```bash
python3 scripts/verify_static.py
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
