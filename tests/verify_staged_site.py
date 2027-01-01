#!/usr/bin/env python3
"""Validate staged _site/ output before uploading to GitHub Pages."""

from __future__ import annotations

import json
import pathlib
import re
import sys

ROOT = pathlib.Path(__file__).resolve().parent.parent
ALLOWED_TOP_LEVEL = {"index.html", "shared", "topics"}
FORBIDDEN_NON_SITE = {"pipeline", "scripts", "tests", "README.md", "topics.json"}


def is_local_ref(url: str) -> bool:
    if not url or url.startswith(("#", "//", "http://", "https://", "mailto:", "data:", "javascript:")):
        return False
    return True


def resolve_local_target(
    site_root: pathlib.Path, page: pathlib.Path, clean_url: str
) -> pathlib.Path:
    if clean_url.startswith("/"):
        return (site_root / clean_url.lstrip("/")).resolve()
    return (page.parent / clean_url).resolve()


def main(argv: list[str]) -> int:
    site_arg = argv[1] if len(argv) > 1 else "_site"
    site_root = pathlib.Path(site_arg).resolve()
    errors: list[str] = []

    if not site_root.is_dir():
        print(f"FAIL: Staged directory does not exist: {site_root}")
        return 1

    # 1. Confirm required top-level entries exist and no non-site entries are staged
    top_level_entries = {p.name for p in site_root.iterdir()}

    for required in sorted(ALLOWED_TOP_LEVEL):
        req_path = site_root / required
        if required == "index.html":
            if not req_path.is_file():
                errors.append(f"MISSING REQUIRED FILE in _site: {required}")
        else:
            if not req_path.is_dir():
                errors.append(f"MISSING REQUIRED DIR in _site: {required}/")

    for forbidden in sorted(FORBIDDEN_NON_SITE):
        if (site_root / forbidden).exists():
            errors.append(f"FORBIDDEN NON-SITE PATH staged in _site: {forbidden}")

    unexpected = sorted(top_level_entries - ALLOWED_TOP_LEVEL)
    for extra in unexpected:
        if extra not in FORBIDDEN_NON_SITE:
            errors.append(f"UNEXPECTED TOP-LEVEL ENTRY staged in _site: {extra}")

    # 2. Verify all staged files stay inside site_root (no escaping symlinks)
    staged_files = [p for p in site_root.rglob("*") if p.is_file() or p.is_symlink()]
    for item in staged_files:
        if not item.resolve().is_relative_to(site_root):
            errors.append(f"PATH ESCAPES _site: {item.relative_to(site_root)}")

    # 3. Verify all expected pages and local href/src links resolve strictly inside _site
    manifest = json.loads((ROOT / "topics.json").read_text(encoding="utf-8"))
    topics = manifest["topics"]
    pages = [site_root / "index.html"] + [
        site_root / "topics" / t["slug"] / "index.html" for t in topics
    ]

    link_count = 0
    for page in pages:
        rel = page.relative_to(site_root)
        if not page.is_file():
            errors.append(f"MISSING PAGE in _site: {rel}")
            continue
        html = page.read_text(encoding="utf-8")
        for attr, val in re.findall(r'\b(href|src)="([^"]+)"', html):
            if not is_local_ref(val):
                continue
            clean = val.split("#", 1)[0].split("?", 1)[0]
            if not clean:
                continue
            link_count += 1
            target = resolve_local_target(site_root, page, clean)
            if not target.is_relative_to(site_root):
                errors.append(f"OUT-OF-SITE {attr} in {rel}: {val}")
            elif not target.exists():
                errors.append(f"BROKEN {attr} in {rel}: {val}")

    if errors:
        print(f"FAIL ({len(errors)} error(s)):")
        for err in errors:
            print(f"  - {err}")
        return 1

    print(
        f"PASS: Verified staged {site_arg}/ "
        f"({len(staged_files)} files, {len(pages)} pages, {link_count} local links; 0 non-site files)."
    )
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv))
