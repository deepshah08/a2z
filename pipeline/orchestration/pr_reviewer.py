#!/usr/bin/env python3
"""
Automated PR Reviewer & Self-Healing Feedback Loop
Scans open PRs across all 10 curriculums:
  - Fetches PR branch
  - Executes 3-Stage Quality Test Suite (audit-all-widgets.js + e2e-browser-audit.py)
  - On Failure: Extracts error traces, comments on PR, and formats feedback for Antigravity / Gemini review
  - On Success: Approves, merges (squash), and updates ledger
"""

import json
import os
import posixpath
import re
import shutil
import subprocess
import sys
import tempfile
from typing import Dict, Any, List, Optional, Tuple

from task_manager import load_ledger, save_ledger, update_session

TRUSTED_REPO_OWNER = "deepshah08"
TRUSTED_AUTHORS = frozenset({"deepshah08"})
TRUSTED_AUTHOR_ASSOCIATIONS = frozenset({"OWNER", "COLLABORATOR", "MEMBER"})
SENSITIVE_PATH_PREFIXES = ("tests/", "pipeline/", ".github/")
SHA_RE = re.compile(r"^[0-9a-fA-F]{40}$")

REPOSITORIES = [
    "a2z-os-fundamentals",
    "a2z-networks-fundamentals",
    "a2z-system-design",
    "a2z-distributed-systems",
    "a2z-storage-engines",
    "a2z-systems-performance",
    "a2z-garbage-collection",
    "a2z-erasure-coding",
    "a2z-computer-architecture",
    "a2z-cfa-l2-quants"
]

def find_workspace_dir():
    current = os.path.dirname(os.path.abspath(__file__))
    candidates = [
        os.path.abspath(os.path.join(current, "../../..")),
        os.path.abspath(os.path.join(current, "../..")),
        os.path.abspath(os.path.join(current, "..")),
        os.getcwd()
    ]
    for p in candidates:
        if any(os.path.exists(os.path.join(p, r)) for r in REPOSITORIES):
            return p
    return candidates[0]

WORKSPACE_DIR = find_workspace_dir()

def list_open_prs(repo_name: str) -> List[Dict[str, Any]]:
    full_repo = f"{TRUSTED_REPO_OWNER}/{repo_name}"
    cmd = [
        "gh", "pr", "list",
        "--repo", full_repo,
        "--state", "open",
        "--json", "number,title,headRefName,headRefOid,url,author,authorAssociation,isCrossRepository,headRepositoryOwner,createdAt,body"
    ]
    try:
        res = subprocess.run(cmd, capture_output=True, text=True, timeout=15)
        if res.returncode == 0:
            parsed = json.loads(res.stdout or "[]")
            if isinstance(parsed, list):
                return parsed
            print(f"⚠️ Unexpected PR list format for {full_repo}; failing closed.")
        return []
    except Exception as e:
        print(f"⚠️ Error checking PRs for {full_repo}: {e}")
        return []

def validate_pr_trust(pr: Any) -> Tuple[bool, str]:
    if not isinstance(pr, dict):
        return False, "Malformed PR payload (expected JSON object)"

    pr_num = pr.get("number")
    if not isinstance(pr_num, int) or isinstance(pr_num, bool) or pr_num <= 0:
        return False, "Missing or invalid PR number"

    is_cross_repo = pr.get("isCrossRepository")
    if is_cross_repo is not False:
        return False, "Cross-repository pull request or missing isCrossRepository"

    head_owner = pr.get("headRepositoryOwner")
    head_owner_login = head_owner.get("login") if isinstance(head_owner, dict) else None
    if not isinstance(head_owner_login, str) or head_owner_login != TRUSTED_REPO_OWNER:
        return False, f"Untrusted headRepositoryOwner: {head_owner_login!r}"

    author = pr.get("author")
    author_login = author.get("login") if isinstance(author, dict) else None
    if not isinstance(author_login, str) or author_login not in TRUSTED_AUTHORS:
        return False, f"Untrusted PR author: {author_login!r}"

    author_assoc = pr.get("authorAssociation")
    if not isinstance(author_assoc, str) or author_assoc not in TRUSTED_AUTHOR_ASSOCIATIONS:
        return False, f"Untrusted authorAssociation: {author_assoc!r}"

    head_sha = pr.get("headRefOid")
    if not isinstance(head_sha, str) or not SHA_RE.fullmatch(head_sha):
        return False, f"Missing or invalid headRefOid: {head_sha!r}"

    head_branch = pr.get("headRefName")
    if not isinstance(head_branch, str) or not head_branch or head_branch.startswith("-"):
        return False, f"Invalid or option-like headRefName: {head_branch!r}"

    return True, "Trusted same-repository pull request"

def get_pr_changed_files(repo_name: str, pr_num: int) -> Optional[List[str]]:
    full_repo = f"{TRUSTED_REPO_OWNER}/{repo_name}"
    cmd = [
        "gh", "pr", "view", str(pr_num),
        "--repo", full_repo,
        "--json", "files"
    ]
    try:
        res = subprocess.run(cmd, capture_output=True, text=True, timeout=15)
        if res.returncode != 0:
            return None
        data = json.loads(res.stdout or "{}")
        if not isinstance(data, dict):
            return None
        files = data.get("files")
        if not isinstance(files, list):
            return None
        paths: List[str] = []
        for entry in files:
            if not isinstance(entry, dict) or not isinstance(entry.get("path"), str):
                return None
            paths.append(entry["path"])
        return paths
    except Exception:
        return None

def find_sensitive_paths(changed_files: List[str]) -> List[str]:
    sensitive: List[str] = []
    sensitive_roots = tuple(prefix.rstrip("/") for prefix in SENSITIVE_PATH_PREFIXES)
    for raw_path in changed_files:
        cleaned = raw_path.replace("\\", "/")
        parts = [p for p in cleaned.split("/") if p]
        if ".." in parts:
            sensitive.append(raw_path)
            continue
        normalized = posixpath.normpath(cleaned.lstrip("/"))
        if normalized in sensitive_roots or normalized.startswith(SENSITIVE_PATH_PREFIXES):
            sensitive.append(raw_path)
    return sensitive

def build_sandboxed_env(sandbox_home: str) -> Dict[str, str]:
    tmp_dir = os.path.join(sandbox_home, "tmp")
    xdg_config = os.path.join(sandbox_home, ".config")
    xdg_cache = os.path.join(sandbox_home, ".cache")
    gh_config = os.path.join(xdg_config, "gh")
    for path in (tmp_dir, xdg_config, xdg_cache, gh_config):
        os.makedirs(path, exist_ok=True)

    env: Dict[str, str] = {
        "PATH": os.environ.get("PATH", "/usr/local/bin:/usr/bin:/bin"),
        "HOME": sandbox_home,
        "TMPDIR": tmp_dir,
        "XDG_CONFIG_HOME": xdg_config,
        "XDG_CACHE_HOME": xdg_cache,
        "GH_CONFIG_DIR": gh_config,
    }
    for safe_key in ("LANG", "LC_ALL", "TZ"):
        if safe_key in os.environ:
            env[safe_key] = os.environ[safe_key]
    return env

def _install_trusted_tests(tmp_worktree: str, main_sha: str) -> Tuple[bool, str]:
    tests_dir = os.path.join(tmp_worktree, "tests")
    if os.path.islink(tests_dir) or os.path.isfile(tests_dir):
        os.unlink(tests_dir)
    elif os.path.isdir(tests_dir):
        shutil.rmtree(tests_dir)

    checkout_res = subprocess.run(
        ["git", "-C", tmp_worktree, "checkout", main_sha, "--", "tests"],
        capture_output=True, text=True, timeout=15
    )
    if checkout_res.returncode != 0:
        return False, f"Failed to restore trusted tests/ from origin/main: {checkout_res.stderr}"
    return True, ""

def run_test_suite_on_branch(repo_name: str, pr_num: int, expected_head_sha: str) -> Tuple[bool, str]:
    if not isinstance(pr_num, int) or isinstance(pr_num, bool) or pr_num <= 0:
        return False, f"Invalid PR number: {pr_num!r}"
    if not isinstance(expected_head_sha, str) or not SHA_RE.fullmatch(expected_head_sha):
        return False, f"Invalid expected head SHA: {expected_head_sha!r}"

    repo_path = os.path.join(WORKSPACE_DIR, repo_name)
    if not os.path.exists(repo_path):
        return False, f"Repository path {repo_path} does not exist"

    # Use a temporary git worktree and isolated sandbox HOME so we don't disrupt
    # the working directory or expose host credentials to test subprocesses.
    tmp_worktree = tempfile.mkdtemp(prefix=f"pr-audit-{repo_name}-")
    sandbox_home = tempfile.mkdtemp(prefix=f"pr-sandbox-home-{repo_name}-")
    try:
        # 1. Fetch trusted origin/main for trusted test harness scripts
        fetch_main = subprocess.run(
            ["git", "-C", repo_path, "fetch", "--no-tags", "--", "origin", "refs/heads/main"],
            capture_output=True, text=True, timeout=30
        )
        if fetch_main.returncode != 0:
            return False, f"Failed to fetch origin/main: {fetch_main.stderr}"

        rev_main = subprocess.run(
            ["git", "-C", repo_path, "rev-parse", "--verify", "FETCH_HEAD^{commit}"],
            capture_output=True, text=True, timeout=15
        )
        if rev_main.returncode != 0:
            return False, f"Failed to resolve origin/main commit: {rev_main.stderr}"
        main_sha = rev_main.stdout.strip().lower()

        # 2. Fetch exact PR head ref using `--` before ref arguments
        fetch_pr = subprocess.run(
            ["git", "-C", repo_path, "fetch", "--no-tags", "--", "origin", f"refs/pull/{pr_num}/head"],
            capture_output=True, text=True, timeout=30
        )
        if fetch_pr.returncode != 0:
            return False, f"Failed to fetch PR #{pr_num} head ref: {fetch_pr.stderr}"

        rev_pr = subprocess.run(
            ["git", "-C", repo_path, "rev-parse", "--verify", "FETCH_HEAD^{commit}"],
            capture_output=True, text=True, timeout=15
        )
        if rev_pr.returncode != 0:
            return False, f"Failed to resolve PR #{pr_num} commit: {rev_pr.stderr}"

        fetched_sha = rev_pr.stdout.strip().lower()
        if fetched_sha != expected_head_sha.lower():
            return (
                False,
                f"Fetched commit {fetched_sha} does not match expected headRefOid {expected_head_sha}"
            )

        # 3. Add detached worktree at the verified commit SHA
        add_res = subprocess.run(
            ["git", "-C", repo_path, "worktree", "add", "--detach", tmp_worktree, fetched_sha],
            capture_output=True, text=True, timeout=15
        )
        if add_res.returncode != 0:
            return False, f"Failed to checkout pinned PR commit {fetched_sha}: {add_res.stderr}"

        # 4. Overwrite worktree tests/ with trusted copies from origin/main
        tests_ok, tests_err = _install_trusted_tests(tmp_worktree, main_sha)
        if not tests_ok:
            return False, tests_err

        sandbox_env = build_sandboxed_env(sandbox_home)

        # 5. Run Stage 1 & 2 in scrubbed environment
        cmd_stage12 = ["node", "tests/audit-all-widgets.js"]
        p12 = subprocess.run(
            cmd_stage12,
            cwd=tmp_worktree,
            env=sandbox_env,
            capture_output=True,
            text=True,
            timeout=30
        )
        if p12.returncode != 0:
            return False, f"Stage 1/2 Unit & Reactivity Audit Failed:\n{p12.stdout}\n{p12.stderr}"

        # 6. Run Stage 3 in isolated Python mode with scrubbed environment
        cmd_stage3 = ["python3", "-I", "tests/e2e-browser-audit.py"]
        p3 = subprocess.run(
            cmd_stage3,
            cwd=tmp_worktree,
            env=sandbox_env,
            capture_output=True,
            text=True,
            timeout=60
        )
        if p3.returncode != 0:
            return False, f"Stage 3 Headless Chrome E2E Audit Failed:\n{p3.stdout}\n{p3.stderr}"

        return True, "All 3 Quality Gate Stages Passed (Static DOM, Reactivity, Live Headless Chrome)!"

    finally:
        # Remove worktree and sandbox home
        subprocess.run(["git", "-C", repo_path, "worktree", "remove", "--force", tmp_worktree], capture_output=True)
        shutil.rmtree(tmp_worktree, ignore_errors=True)
        shutil.rmtree(sandbox_home, ignore_errors=True)

def review_open_prs(auto_merge: bool = True) -> List[Dict[str, Any]]:
    results = []
    print("\n======================================================")
    print("AUTOMATED PR QUALITY REVIEW & SELF-HEALING ENGINE")
    print("======================================================")

    for repo_name in REPOSITORIES:
        prs = list_open_prs(repo_name)
        if not prs:
            continue

        full_repo = f"{TRUSTED_REPO_OWNER}/{repo_name}"
        print(f"\n📂 {full_repo}: Found {len(prs)} open PR(s)")

        for pr in prs:
            trusted, trust_reason = validate_pr_trust(pr)
            pr_num = pr.get("number") if isinstance(pr, dict) else None
            pr_title = pr.get("title", "") if isinstance(pr, dict) else ""
            head_branch = pr.get("headRefName", "") if isinstance(pr, dict) else ""
            pr_url = pr.get("url", "") if isinstance(pr, dict) else ""

            if not trusted:
                print(f"  🛑 Skipping PR #{pr_num}: {trust_reason}")
                results.append({
                    "repo": repo_name,
                    "pr_number": pr_num,
                    "title": pr_title,
                    "url": pr_url,
                    "passed": False,
                    "skipped": True,
                    "details": f"Skipped by trust gate: {trust_reason}"
                })
                continue

            head_sha = pr["headRefOid"].lower()
            print(f"  🔍 Auditing PR #{pr_num}: \"{pr_title}\" ({head_branch} @ {head_sha[:12]})...")

            passed, details = run_test_suite_on_branch(repo_name, pr_num, head_sha)
            status_entry = {
                "repo": repo_name,
                "pr_number": pr_num,
                "title": pr_title,
                "url": pr_url,
                "passed": passed,
                "skipped": False,
                "details": details
            }
            results.append(status_entry)

            if passed:
                print(f"     ✅ PASSED Quality Gate!")
                if auto_merge:
                    changed_files = get_pr_changed_files(repo_name, pr_num)
                    if changed_files is None:
                        print(f"     🛑 Auto-merge blocked for PR #{pr_num}: unable to inspect changed files.")
                        status_entry["auto_merge_blocked"] = True
                        status_entry["auto_merge_block_reason"] = "Unable to inspect changed files via gh pr view"
                        continue

                    sensitive_paths = find_sensitive_paths(changed_files)
                    if sensitive_paths:
                        print(f"     🛑 Auto-merge blocked for PR #{pr_num}: modifies sensitive paths ({', '.join(sensitive_paths)}). Manual review required.")
                        status_entry["auto_merge_blocked"] = True
                        status_entry["auto_merge_block_reason"] = f"Modifies sensitive paths: {', '.join(sensitive_paths)}"
                        continue

                    # Approve
                    subprocess.run([
                        "gh", "pr", "review", str(pr_num),
                        "--repo", full_repo,
                        "--approve",
                        "--body", "✨ **Quality Gate Passed**: Verified via 3-Stage Automated Quality Suite (KaTeX formatting, interactive simulator reactivity, headless Chrome compositor raster)."
                    ], capture_output=True)
                    # Squash Merge pinned to the exact tested commit SHA
                    merge_res = subprocess.run([
                        "gh", "pr", "merge", str(pr_num),
                        "--repo", full_repo,
                        "--squash",
                        "--delete-branch",
                        "--match-head-commit", head_sha
                    ], capture_output=True, text=True)
                    if merge_res.returncode == 0:
                        print(f"     🚀 Merged PR #{pr_num} into main!")
                        update_session(
                            session_id=str(pr_num),
                            status="completed",
                            pr_url=pr_url,
                            event_message="PR passed tests and merged automatically."
                        )
                    else:
                        print(f"     ⚠️ Merge warning: {merge_res.stderr.strip()}")
            else:
                print(f"     ❌ FAILED Quality Gate. Formatting feedback...")
                # Comment failure trace on PR
                feedback_body = f"""### ⚠️ Automated Quality Gate Failed

The automated 3-stage validation suite caught issues on this branch:

```text
{details[:2000]}
```

**Required remediation**:
1. Check that all canvas elements match their `data-viz` registrations.
2. Ensure segmented controls use `.seg-track` and set `aria-pressed="true"`.
3. Verify zero uncaught JavaScript errors in headless browser.
"""
                subprocess.run([
                    "gh", "pr", "comment", str(pr_num),
                    "--repo", full_repo,
                    "--body", feedback_body
                ], capture_output=True)
                print(f"     💬 Posted diagnostic feedback on PR #{pr_num}")

    print("\n======================================================\n")
    return results

if __name__ == "__main__":
    review_open_prs(auto_merge=True)
