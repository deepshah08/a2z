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
SUPPORTED_SANDBOX_BACKENDS = frozenset({"docker", "bwrap", "unshare", "sandbox-exec"})
SANDBOX_INTERNAL_HOME = "/sandbox-home"
SANDBOX_INTERNAL_WORKSPACE = "/workspace"
_UNSHARE_PIVOT_ROOT_SCRIPT = """
set -eu
ROOT="$1"
WT="$2"
shift 2

mount --make-rprivate /
mount -t tmpfs -o mode=755 tmpfs "$ROOT"
mkdir -p \
    "$ROOT/workspace" \
    "$ROOT/sandbox-home" \
    "$ROOT/sandbox-home/tmp" \
    "$ROOT/sandbox-home/.config/gh" \
    "$ROOT/sandbox-home/.cache" \
    "$ROOT/tmp" \
    "$ROOT/proc" \
    "$ROOT/dev" \
    "$ROOT/oldroot"
chmod 1777 "$ROOT/tmp"

for d in usr bin sbin lib lib64 etc opt; do
    if [ -L "/$d" ]; then
        ln -s "$(readlink "/$d")" "$ROOT/$d"
    elif [ -d "/$d" ]; then
        mkdir -p "$ROOT/$d"
        mount --rbind "/$d" "$ROOT/$d"
        mount -o remount,ro,rbind "$ROOT/$d" 2>/dev/null || true
    fi
done

mount --rbind /dev "$ROOT/dev"
mount -t proc proc "$ROOT/proc"
mount --bind "$WT" "$ROOT/workspace"
mount -o remount,ro,bind "$ROOT/workspace" 2>/dev/null \
    || mount -o remount,ro,nosuid,nodev,bind "$ROOT/workspace" 2>/dev/null \
    || true

cd "$ROOT"
pivot_root . oldroot
umount -l /oldroot
rmdir /oldroot
cd /workspace
exec "$@"
""".strip()
_UNSHARE_PROBE_CACHE: Optional[bool] = None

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

def build_sandboxed_env(sandbox_home: str, *, create_dirs: bool = True) -> Dict[str, str]:
    tmp_dir = posixpath.join(sandbox_home, "tmp")
    xdg_config = posixpath.join(sandbox_home, ".config")
    xdg_cache = posixpath.join(sandbox_home, ".cache")
    gh_config = posixpath.join(xdg_config, "gh")
    if create_dirs:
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


def _probe_unshare_sandbox() -> bool:
    global _UNSHARE_PROBE_CACHE
    if _UNSHARE_PROBE_CACHE is not None:
        return _UNSHARE_PROBE_CACHE
    if not sys.platform.startswith("linux") or not shutil.which("unshare"):
        _UNSHARE_PROBE_CACHE = False
        return False
    probe_root = tempfile.mkdtemp(prefix="pr-unshare-probe-root-")
    probe_wt = tempfile.mkdtemp(prefix="pr-unshare-probe-wt-")
    try:
        res = subprocess.run(
            [
                "unshare",
                "--user",
                "--map-root-user",
                "--net",
                "--mount",
                "--pid",
                "--fork",
                "--",
                "/bin/sh",
                "-c",
                _UNSHARE_PIVOT_ROOT_SCRIPT,
                "sandbox",
                probe_root,
                probe_wt,
                "/bin/true",
            ],
            capture_output=True,
            text=True,
            timeout=10,
        )
        _UNSHARE_PROBE_CACHE = res.returncode == 0
    except Exception:
        _UNSHARE_PROBE_CACHE = False
    finally:
        shutil.rmtree(probe_root, ignore_errors=True)
        shutil.rmtree(probe_wt, ignore_errors=True)
    return _UNSHARE_PROBE_CACHE


def detect_sandbox_backend(preferred: Optional[str] = None) -> Tuple[Optional[str], str]:
    """Select an OS/container restricted runner enforcing filesystem and network isolation."""
    requested = (preferred if preferred is not None else os.environ.get("PR_SANDBOX_BACKEND", "auto")).strip().lower()
    docker_image = os.environ.get("PR_SANDBOX_DOCKER_IMAGE", "").strip()

    if requested != "auto":
        if requested not in SUPPORTED_SANDBOX_BACKENDS:
            return (
                None,
                f"Unsupported PR_SANDBOX_BACKEND={requested!r}. "
                f"Must be one of {sorted(SUPPORTED_SANDBOX_BACKENDS)} or 'auto'.",
            )
        if requested == "docker":
            if not shutil.which("docker"):
                return None, "Requested PR_SANDBOX_BACKEND='docker' but 'docker' binary was not found."
            if not docker_image:
                return None, "Requested PR_SANDBOX_BACKEND='docker' but PR_SANDBOX_DOCKER_IMAGE is not set."
            return "docker", f"docker ({docker_image})"
        if requested == "bwrap":
            if not sys.platform.startswith("linux") or not shutil.which("bwrap"):
                return None, "Requested PR_SANDBOX_BACKEND='bwrap' but 'bwrap' is unavailable on this host."
            return "bwrap", "bwrap"
        if requested == "unshare":
            if not _probe_unshare_sandbox():
                return None, "Requested PR_SANDBOX_BACKEND='unshare' but Linux user/mount/net namespaces are unavailable."
            return "unshare", "unshare"
        if requested == "sandbox-exec":
            if sys.platform != "darwin" or not shutil.which("sandbox-exec"):
                return None, "Requested PR_SANDBOX_BACKEND='sandbox-exec' but macOS sandbox-exec is unavailable."
            return "sandbox-exec", "sandbox-exec"

    if docker_image and shutil.which("docker"):
        return "docker", f"docker ({docker_image})"
    if sys.platform.startswith("linux"):
        if shutil.which("bwrap"):
            return "bwrap", "bwrap"
        if _probe_unshare_sandbox():
            return "unshare", "unshare"
    if sys.platform == "darwin" and shutil.which("sandbox-exec"):
        return "sandbox-exec", "sandbox-exec"

    return (
        None,
        "No restricted OS/container sandbox runner available (tried docker, bwrap, unshare, sandbox-exec). "
        "Refusing to run PR tests unsandboxed.",
    )


def _escape_seatbelt_path(path: str) -> str:
    return path.replace("\\", "\\\\").replace('"', '\\"')


def build_macos_sandbox_profile(worktree: str, sandbox_home: str) -> str:
    wt = _escape_seatbelt_path(os.path.realpath(worktree))
    shome = _escape_seatbelt_path(os.path.realpath(sandbox_home))
    return "\n".join([
        "(version 1)",
        "(deny default)",
        "(deny network*)",
        "(allow process-exec* process-fork sysctl-read mach-lookup signal)",
        "(allow file-read*",
        '    (subpath "/usr")',
        '    (subpath "/bin")',
        '    (subpath "/sbin")',
        '    (subpath "/System")',
        '    (subpath "/Library")',
        '    (subpath "/opt")',
        '    (subpath "/private/etc")',
        '    (subpath "/Applications")',
        f'    (subpath "{wt}"))',
        "(allow file-read* file-write*",
        f'    (subpath "{shome}")',
        '    (subpath "/private/tmp")',
        '    (subpath "/dev"))',
    ])


def build_restricted_runner_command(
    backend: str,
    command: List[str],
    worktree: str,
    env: Dict[str, str],
    *,
    docker_image: str = "",
    newroot: Optional[str] = None,
    profile_path: Optional[str] = None,
) -> List[str]:
    abs_worktree = os.path.abspath(worktree)

    if backend == "docker":
        if not docker_image:
            raise ValueError("docker_image is required for docker backend")
        cmd = [
            "docker", "run", "--rm",
            "--network=none",
            "--read-only",
            "--cap-drop=ALL",
            "--security-opt=no-new-privileges:true",
            "--pids-limit=256",
            "--memory=1g",
            "--mount", f"type=bind,src={abs_worktree},dst={SANDBOX_INTERNAL_WORKSPACE},readonly",
            "--tmpfs", "/tmp:rw,noexec,nosuid,size=256m",
            "--tmpfs", f"{SANDBOX_INTERNAL_HOME}:rw,noexec,nosuid,size=128m",
            "--workdir", SANDBOX_INTERNAL_WORKSPACE,
        ]
        for key, val in env.items():
            if key != "PATH":
                cmd.extend(["-e", f"{key}={val}"])
        cmd.append(docker_image)
        cmd.extend(command)
        return cmd

    if backend == "bwrap":
        cmd = [
            "bwrap",
            "--unshare-all",
            "--die-with-parent",
            "--new-session",
            "--clearenv",
            "--proc", "/proc",
            "--dev", "/dev",
            "--tmpfs", "/tmp",
            "--tmpfs", SANDBOX_INTERNAL_HOME,
            "--dir", posixpath.join(SANDBOX_INTERNAL_HOME, "tmp"),
            "--dir", posixpath.join(SANDBOX_INTERNAL_HOME, ".config", "gh"),
            "--dir", posixpath.join(SANDBOX_INTERNAL_HOME, ".cache"),
        ]
        for sys_dir in ("/usr", "/bin", "/sbin", "/lib", "/lib64", "/etc", "/opt"):
            if os.path.islink(sys_dir):
                cmd.extend(["--symlink", os.readlink(sys_dir), sys_dir])
            elif os.path.isdir(sys_dir):
                cmd.extend(["--ro-bind", sys_dir, sys_dir])
        cmd.extend([
            "--ro-bind", abs_worktree, SANDBOX_INTERNAL_WORKSPACE,
            "--chdir", SANDBOX_INTERNAL_WORKSPACE,
        ])
        for key, val in env.items():
            cmd.extend(["--setenv", key, val])
        cmd.append("--")
        cmd.extend(command)
        return cmd

    if backend == "unshare":
        if not newroot:
            raise ValueError("newroot directory is required for unshare backend")
        return [
            "unshare",
            "--user",
            "--map-root-user",
            "--net",
            "--mount",
            "--pid",
            "--fork",
            "--",
            "/bin/sh",
            "-c",
            _UNSHARE_PIVOT_ROOT_SCRIPT,
            "sandbox",
            os.path.abspath(newroot),
            abs_worktree,
            *command,
        ]

    if backend == "sandbox-exec":
        if not profile_path:
            raise ValueError("profile_path is required for sandbox-exec backend")
        return ["sandbox-exec", "-f", os.path.abspath(profile_path), "--", *command]

    raise ValueError(f"Unsupported sandbox backend: {backend!r}")


def run_sandboxed_command(
    command: List[str],
    worktree: str,
    timeout: int,
    backend: Optional[str] = None,
) -> subprocess.CompletedProcess:
    selected, detail = detect_sandbox_backend(backend)
    if selected is None:
        raise RuntimeError(detail)

    temp_dirs: List[str] = []
    temp_files: List[str] = []
    try:
        if selected == "sandbox-exec":
            sandbox_home = tempfile.mkdtemp(prefix="pr-sandbox-home-")
            temp_dirs.append(sandbox_home)
            sandbox_env = build_sandboxed_env(sandbox_home, create_dirs=True)
            profile_fd, profile_path = tempfile.mkstemp(prefix="pr-sandbox-", suffix=".sb")
            temp_files.append(profile_path)
            with os.fdopen(profile_fd, "w", encoding="utf-8") as f:
                f.write(build_macos_sandbox_profile(worktree, sandbox_home))
            runner_cmd = build_restricted_runner_command(
                selected, command, worktree, sandbox_env, profile_path=profile_path
            )
            return subprocess.run(
                runner_cmd,
                cwd=worktree,
                env=sandbox_env,
                capture_output=True,
                text=True,
                timeout=timeout,
            )

        sandbox_env = build_sandboxed_env(SANDBOX_INTERNAL_HOME, create_dirs=False)
        if selected == "unshare":
            newroot = tempfile.mkdtemp(prefix="pr-sandbox-root-")
            temp_dirs.append(newroot)
            runner_cmd = build_restricted_runner_command(
                selected, command, worktree, sandbox_env, newroot=newroot
            )
            return subprocess.run(
                runner_cmd,
                env=sandbox_env,
                capture_output=True,
                text=True,
                timeout=timeout,
            )

        if selected == "bwrap":
            runner_cmd = build_restricted_runner_command(selected, command, worktree, sandbox_env)
            return subprocess.run(
                runner_cmd,
                env=sandbox_env,
                capture_output=True,
                text=True,
                timeout=timeout,
            )

        # docker
        docker_image = os.environ.get("PR_SANDBOX_DOCKER_IMAGE", "").strip()
        runner_cmd = build_restricted_runner_command(
            selected, command, worktree, sandbox_env, docker_image=docker_image
        )
        return subprocess.run(
            runner_cmd,
            capture_output=True,
            text=True,
            timeout=timeout,
        )
    finally:
        for path in temp_files:
            try:
                os.unlink(path)
            except OSError:
                pass
        for path in temp_dirs:
            shutil.rmtree(path, ignore_errors=True)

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

    sandbox_backend, sandbox_detail = detect_sandbox_backend()
    if sandbox_backend is None:
        return False, sandbox_detail

    # Use a temporary git worktree and an OS/container restricted runner so test
    # subprocesses are isolated from host credentials, host filesystem, and network.
    tmp_worktree = tempfile.mkdtemp(prefix=f"pr-audit-{repo_name}-")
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

        # 5. Run Stage 1 & 2 inside restricted runner (filesystem + network + env isolated)
        cmd_stage12 = ["node", "tests/audit-all-widgets.js"]
        p12 = run_sandboxed_command(cmd_stage12, tmp_worktree, timeout=30, backend=sandbox_backend)
        if p12.returncode != 0:
            return False, f"Stage 1/2 Unit & Reactivity Audit Failed ({sandbox_detail}):\n{p12.stdout}\n{p12.stderr}"

        # 6. Run Stage 3 in isolated Python mode inside restricted runner
        cmd_stage3 = ["python3", "-I", "tests/e2e-browser-audit.py"]
        p3 = run_sandboxed_command(cmd_stage3, tmp_worktree, timeout=60, backend=sandbox_backend)
        if p3.returncode != 0:
            return False, f"Stage 3 Headless Chrome E2E Audit Failed ({sandbox_detail}):\n{p3.stdout}\n{p3.stderr}"

        return True, f"All 3 Quality Gate Stages Passed (Static DOM, Reactivity, Live Headless Chrome; sandbox={sandbox_detail})!"

    finally:
        # Remove worktree
        subprocess.run(["git", "-C", repo_path, "worktree", "remove", "--force", tmp_worktree], capture_output=True)
        shutil.rmtree(tmp_worktree, ignore_errors=True)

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
