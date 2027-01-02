#!/usr/bin/env python3
"""Shared static verification entry point for CI, GitHub Pages, and local runs."""

from __future__ import annotations

import json
import os
import pathlib
import subprocess
import sys

ROOT = pathlib.Path(__file__).resolve().parent.parent
EXCLUDED_DIRS = {".git", "_site"}


def get_pycache_prefix() -> str:
    """Resolve PYTHONPYCACHEPREFIX from RUNNER_TEMP, TMPDIR, or /tmp."""
    base = os.environ.get("RUNNER_TEMP") or os.environ.get("TMPDIR") or "/tmp"
    return str(pathlib.Path(base) / "pycache")


def find_files(root: pathlib.Path, suffix: str) -> list[pathlib.Path]:
    """Return sorted relative file paths matching suffix while excluding .git and _site."""
    matches: list[pathlib.Path] = []
    for dirpath, dirnames, filenames in os.walk(root):
        dirnames[:] = sorted(d for d in dirnames if d not in EXCLUDED_DIRS)
        rel_dir = pathlib.Path(dirpath).relative_to(root)
        for filename in sorted(filenames):
            if filename.endswith(suffix):
                matches.append(rel_dir / filename)
    return sorted(matches)


def run_command(
    cmd: list[str],
    *,
    cwd: pathlib.Path,
    env: dict[str, str] | None = None,
) -> int:
    """Execute a subprocess command and return its exit code."""
    sys.stdout.flush()
    sys.stderr.flush()
    try:
        completed = subprocess.run(cmd, cwd=cwd, env=env, check=False)
    except FileNotFoundError as exc:
        print(f"FAIL: Required executable not found: {exc.filename}", file=sys.stderr, flush=True)
        return 1
    return completed.returncode


def check_hub_drift(root: pathlib.Path, env: dict[str, str]) -> int:
    """Rebuild generated hub files and verify zero git diff."""
    print("[1/5] Check generated hub drift")
    rc = run_command([sys.executable, "scripts/build_hub.py"], cwd=root, env=env)
    if rc != 0:
        print(
            f"FAIL: Hub build drift check failed (scripts/build_hub.py exited with {rc}).",
            file=sys.stderr,
        )
        return rc

    rc = run_command(["git", "diff", "--exit-code"], cwd=root, env=env)
    if rc != 0:
        print(
            f"FAIL: Hub build drift check failed (git diff --exit-code exited with {rc}).",
            file=sys.stderr,
        )
        return rc

    print("PASS: No generated hub drift detected.")
    return 0


def check_hub_integrity(root: pathlib.Path, env: dict[str, str]) -> int:
    """Run static hub integrity verification."""
    print("[2/5] Verify Hub Integrity")
    rc = run_command([sys.executable, "tests/verify_hub.py"], cwd=root, env=env)
    if rc != 0:
        print(
            f"FAIL: Hub integrity check failed (tests/verify_hub.py exited with {rc}).",
            file=sys.stderr,
        )
        return rc
    return 0


def check_js_syntax(root: pathlib.Path) -> int:
    """Validate syntax of all JavaScript files using node --check."""
    print("[3/5] Validate JavaScript syntax")
    js_files = find_files(root, ".js")
    failed: list[pathlib.Path] = []
    exit_code = 0

    for rel_path in js_files:
        rc = run_command(["node", "--check", str(rel_path)], cwd=root)
        if rc != 0:
            failed.append(rel_path)
            if exit_code == 0:
                exit_code = rc

    if failed:
        joined = ", ".join(str(p) for p in failed)
        print(f"FAIL: JavaScript syntax check failed for: {joined}", file=sys.stderr)
        return exit_code or 1

    print(f"PASS: Validated {len(js_files)} JavaScript files.")
    return 0


def check_python_syntax(root: pathlib.Path, env: dict[str, str]) -> int:
    """Validate syntax of all Python files using py_compile with PYTHONPYCACHEPREFIX."""
    print("[4/5] Validate Python syntax")
    py_files = find_files(root, ".py")
    if py_files:
        rc = run_command(
            [sys.executable, "-m", "py_compile", *(str(p) for p in py_files)],
            cwd=root,
            env=env,
        )
        if rc != 0:
            print(
                f"FAIL: Python syntax check failed (py_compile exited with {rc}).",
                file=sys.stderr,
            )
            return rc

    print(f"PASS: Validated {len(py_files)} Python files.")
    return 0


def check_json_syntax(root: pathlib.Path) -> int:
    """Validate syntax of all JSON files and fail if none exist."""
    print("[5/5] Validate JSON syntax")
    json_files = find_files(root, ".json")
    if not json_files:
        print("FAIL: JSON syntax check failed: No JSON files found.", file=sys.stderr)
        return 1

    errors: list[str] = []
    for rel_path in json_files:
        full_path = root / rel_path
        try:
            json.loads(full_path.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError) as exc:
            errors.append(f"{rel_path}: {exc}")

    if errors:
        print("FAIL: JSON syntax check failed:", file=sys.stderr)
        for err in errors:
            print(f"  - {err}", file=sys.stderr)
        return 1

    print(f"PASS: Validated {len(json_files)} JSON files.")
    return 0


def main() -> int:
    """Run all five static checks in order and return 0 only if all pass."""
    py_env = {**os.environ, "PYTHONPYCACHEPREFIX": get_pycache_prefix()}

    checks = (
        lambda: check_hub_drift(ROOT, py_env),
        lambda: check_hub_integrity(ROOT, py_env),
        lambda: check_js_syntax(ROOT),
        lambda: check_python_syntax(ROOT, py_env),
        lambda: check_json_syntax(ROOT),
    )

    for check in checks:
        rc = check()
        if rc != 0:
            return rc

    print("ALL STATIC CHECKS PASSED.")
    return 0


if __name__ == "__main__":
    sys.exit(main())
