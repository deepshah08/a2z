# Repository Guidelines for Contributors & Coding Agents

`deepshah08/a2z` is a zero-build static interactive learning hub consolidating 10 `a2z-*` field guides under a shared asset layer (`shared/v1`, `shared/v2`), a unified switcher navbar (`shared/hub-nav.css`), and a generated root index (`index.html`).

## Architecture & Guardrails

- **Zero-build web architecture**: Keep the repository free of heavyweight JavaScript build tools, bundlers, or `node_modules/`.
- **Do not commit runtime state**: `pipeline/orchestration/state/*.json`, `__pycache__/`, and `.ruff_cache/` are gitignored. The orchestration scripts recreate `pipeline/orchestration/state/` automatically at runtime.
- **Keep Ruff rules strict**: Do not disable rules in `pyproject.toml` or add blanket `# noqa` suppressions.

## Pre-Commit Setup

Install `pre-commit` and register the local git hooks once per clone:

```bash
pip install pre-commit   # or: pipx install pre-commit
pre-commit install
```

Run all configured hooks across the entire repository:

```bash
pre-commit run --all-files
```

## Local Verification Commands

Run these checks locally before committing or opening a pull request:

1. **Python lint and formatting (Ruff)**
   ```bash
   ruff check .
   ruff format --check .
   ```
2. **JavaScript syntax check**
   ```bash
   find . -name '*.js' -not -path './.git/*' -exec node --check {} \;
   ```
   *(Or for a single file: `node --check path/to/file.js`)*
3. **Hub static integrity check**
   ```bash
   python3 tests/verify_hub.py
   ```
4. **End-to-end headless Chrome audit** *(requires Chrome or Chromium; exits with code `1` if missing)*
   ```bash
   python3 tests/e2e-browser-audit.py
   ```

## Rebuilding the Hub

When modifying `topics.json` or shared navigation markup, regenerate `index.html` and topic navbars, then re-verify:

```bash
python3 scripts/build_hub.py
python3 tests/verify_hub.py
```
