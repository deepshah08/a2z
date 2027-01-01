#!/usr/bin/env python3
"""
Regression test suite for pipeline/orchestration/pr_reviewer.py.

Verifies:
  - Strict fail-closed trust checks (cross-repo forks, untrusted authors,
    untrusted headRepositoryOwner, untrusted authorAssociation, missing/null fields,
    option-like branch names).
  - Exact pinned PR commit checkout via refs/pull/<num>/head verified against headRefOid
    and --match-head-commit passed to gh pr merge.
  - Ref confusion protection (headRefName="main" cannot trick checkout into testing main).
  - Sandboxed test execution with scrubbed environment (no GH_TOKEN, GITHUB_TOKEN, or
    host ~/.config/gh) and trusted tests/ restored from origin/main.
  - Auto-merge blocked when PR modifies tests/, pipeline/, or .github/ (or when
    changed files cannot be inspected).
"""

import json
import os
import stat
import subprocess
import sys
import tempfile
import unittest

REPO_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
ORCH_DIR = os.path.join(REPO_ROOT, "pipeline", "orchestration")
PR_REVIEWER_SCRIPT = os.path.join(ORCH_DIR, "pr_reviewer.py")

if ORCH_DIR not in sys.path:
    sys.path.insert(0, ORCH_DIR)

import pr_reviewer  # noqa: E402


def _git(cwd: str, *args: str) -> str:
    env = os.environ.copy()
    env.update({
        "GIT_AUTHOR_NAME": "Test User",
        "GIT_AUTHOR_EMAIL": "test@example.com",
        "GIT_COMMITTER_NAME": "Test User",
        "GIT_COMMITTER_EMAIL": "test@example.com",
    })
    res = subprocess.run(
        ["git", *args],
        cwd=cwd,
        env=env,
        capture_output=True,
        text=True,
        check=True,
    )
    return res.stdout.strip()


def _write_file(path: str, content: str) -> None:
    os.makedirs(os.path.dirname(path), exist_ok=True)
    with open(path, "w", encoding="utf-8") as f:
        f.write(content)


class PRReviewerUnitTests(unittest.TestCase):
    def _valid_pr(self) -> dict:
        return {
            "number": 42,
            "title": "Add interactive visualizer",
            "headRefName": "feat/visualizer",
            "headRefOid": "a" * 40,
            "url": "https://github.com/deepshah08/a2z-os-fundamentals/pull/42",
            "author": {"login": "deepshah08"},
            "authorAssociation": "OWNER",
            "isCrossRepository": False,
            "headRepositoryOwner": {"login": "deepshah08"},
            "createdAt": "2026-01-01T00:00:00Z",
            "body": "Curriculum update",
        }

    def test_validate_pr_trust_accepts_trusted_same_repo_pr(self):
        ok, _ = pr_reviewer.validate_pr_trust(self._valid_pr())
        self.assertTrue(ok)

    def test_validate_pr_trust_rejects_cross_repo_fork(self):
        pr = self._valid_pr()
        pr["isCrossRepository"] = True
        ok, reason = pr_reviewer.validate_pr_trust(pr)
        self.assertFalse(ok)
        self.assertIn("Cross-repository", reason)

    def test_validate_pr_trust_rejects_untrusted_author(self):
        pr = self._valid_pr()
        pr["author"] = {"login": "external-untrusted-user"}
        ok, reason = pr_reviewer.validate_pr_trust(pr)
        self.assertFalse(ok)
        self.assertIn("author", reason)

    def test_validate_pr_trust_rejects_untrusted_head_owner(self):
        pr = self._valid_pr()
        pr["headRepositoryOwner"] = {"login": "attacker"}
        ok, reason = pr_reviewer.validate_pr_trust(pr)
        self.assertFalse(ok)
        self.assertIn("headRepositoryOwner", reason)

    def test_validate_pr_trust_rejects_untrusted_association(self):
        pr = self._valid_pr()
        pr["authorAssociation"] = "NONE"
        ok, reason = pr_reviewer.validate_pr_trust(pr)
        self.assertFalse(ok)
        self.assertIn("authorAssociation", reason)

    def test_validate_pr_trust_rejects_option_like_branch(self):
        pr = self._valid_pr()
        pr["headRefName"] = "--upload-pack=evil"
        ok, reason = pr_reviewer.validate_pr_trust(pr)
        self.assertFalse(ok)
        self.assertIn("option-like", reason)

    def test_validate_pr_trust_fails_closed_on_missing_or_null_fields(self):
        for field in (
            "number",
            "isCrossRepository",
            "headRepositoryOwner",
            "author",
            "authorAssociation",
            "headRefOid",
            "headRefName",
        ):
            pr_missing = self._valid_pr()
            del pr_missing[field]
            ok, _ = pr_reviewer.validate_pr_trust(pr_missing)
            self.assertFalse(ok, f"Expected failure when {field} is missing")

            pr_null = self._valid_pr()
            pr_null[field] = None
            ok, _ = pr_reviewer.validate_pr_trust(pr_null)
            self.assertFalse(ok, f"Expected failure when {field} is None")

        ok, _ = pr_reviewer.validate_pr_trust("not-a-dict")
        self.assertFalse(ok)

    def test_find_sensitive_paths(self):
        self.assertEqual(pr_reviewer.find_sensitive_paths(["index.html", "assets/viz.js"]), [])
        self.assertEqual(
            pr_reviewer.find_sensitive_paths([
                "index.html",
                "tests/audit-all-widgets.js",
                "pipeline/orchestration/pr_reviewer.py",
                ".github/workflows/pages.yml",
                "./tests/other.js",
                "../escape.js",
            ]),
            [
                "tests/audit-all-widgets.js",
                "pipeline/orchestration/pr_reviewer.py",
                ".github/workflows/pages.yml",
                "./tests/other.js",
                "../escape.js",
            ],
        )

    def test_build_restricted_runner_command_docker_hardening(self):
        env = pr_reviewer.build_sandboxed_env("/sandbox-home", create_dirs=False)
        cmd = pr_reviewer.build_restricted_runner_command(
            "docker",
            ["node", "tests/audit-all-widgets.js"],
            "/tmp/wt",
            env,
            docker_image="a2z-pr-runner:latest",
        )
        self.assertEqual(cmd[:3], ["docker", "run", "--rm"])
        self.assertIn("--network=none", cmd)
        self.assertIn("--read-only", cmd)
        self.assertIn("--cap-drop=ALL", cmd)
        self.assertIn("--security-opt=no-new-privileges:true", cmd)
        self.assertIn("type=bind,src=/tmp/wt,dst=/workspace,readonly", cmd)
        self.assertEqual(cmd[-3:], ["a2z-pr-runner:latest", "node", "tests/audit-all-widgets.js"])

    def test_build_restricted_runner_command_bwrap_hardening(self):
        env = pr_reviewer.build_sandboxed_env("/sandbox-home", create_dirs=False)
        cmd = pr_reviewer.build_restricted_runner_command(
            "bwrap",
            ["node", "tests/audit-all-widgets.js"],
            "/tmp/wt",
            env,
        )
        self.assertEqual(cmd[0], "bwrap")
        self.assertIn("--unshare-all", cmd)
        self.assertIn("--clearenv", cmd)
        self.assertIn("--ro-bind", cmd)
        self.assertIn("/workspace", cmd)
        self.assertEqual(cmd[-3:], ["--", "node", "tests/audit-all-widgets.js"])

    def test_build_macos_sandbox_profile_denies_default_and_network(self):
        profile = pr_reviewer.build_macos_sandbox_profile("/tmp/wt", "/tmp/sandbox-home")
        self.assertIn("(deny default)", profile)
        self.assertIn("(deny network*)", profile)
        self.assertIn("(allow file-read*", profile)
        self.assertIn("(allow file-read* file-write*", profile)

    def test_detect_sandbox_backend_fails_closed_on_invalid_or_unconfigured(self):
        backend, reason = pr_reviewer.detect_sandbox_backend("none")
        self.assertIsNone(backend)
        self.assertIn("Unsupported", reason)

        old_img = os.environ.pop("PR_SANDBOX_DOCKER_IMAGE", None)
        try:
            backend, reason = pr_reviewer.detect_sandbox_backend("docker")
            self.assertIsNone(backend)
            self.assertTrue("PR_SANDBOX_DOCKER_IMAGE" in reason or "docker" in reason)
        finally:
            if old_img is not None:
                os.environ["PR_SANDBOX_DOCKER_IMAGE"] = old_img


class PRReviewerIntegrationTests(unittest.TestCase):
    """End-to-end tests running pr_reviewer.py against a bare git repo and mocked gh CLI."""

    def setUp(self):
        self.run_dir = tempfile.mkdtemp(prefix="pr-reviewer-test-")
        self.bin_dir = os.path.join(self.run_dir, "bin")
        self.workspace_dir = os.path.join(self.run_dir, "workspace")
        self.bare_repo = os.path.join(self.run_dir, "origin.git")
        self.seed_repo = os.path.join(self.run_dir, "seed")
        self.work_repo = os.path.join(self.workspace_dir, "a2z-os-fundamentals")
        self.gh_log = os.path.join(self.run_dir, "gh_calls.jsonl")
        self.gh_prs_file = os.path.join(self.run_dir, "gh_prs.json")
        self.gh_files_file = os.path.join(self.run_dir, "gh_files.json")
        self.gh_merge_fail_flag = os.path.join(self.run_dir, "gh_merge_fail")
        self.canary_file = os.path.join(self.run_dir, "host_exec_canary.txt")
        self.host_secret_file = os.path.join(self.run_dir, "host_secret_hosts.yml")

        os.makedirs(self.bin_dir, exist_ok=True)
        os.makedirs(self.workspace_dir, exist_ok=True)
        _write_file(self.host_secret_file, "github.com:\n  oauth_token: ghp_host_secret_file_token\n")

        # Initialize bare origin repo with default branch main
        _git(self.run_dir, "init", "--bare", "--initial-branch=main", self.bare_repo)
        _git(self.run_dir, "clone", self.bare_repo, self.seed_repo)

        # Seed trusted main branch with clean tests that verify sandbox isolation in-process
        _write_file(os.path.join(self.seed_repo, "index.html"), "<html><body>v1</body></html>\n")
        _write_file(
            os.path.join(self.seed_repo, "tests", "audit-all-widgets.js"),
            (
                "const fs = require('fs');\n"
                "if (process.env.GH_TOKEN || process.env.GITHUB_TOKEN) {\n"
                "  console.error('LEAKED_TOKEN'); process.exit(2);\n"
                "}\n"
                "if (!process.env.HOME || !process.env.XDG_CONFIG_HOME.startsWith(process.env.HOME) || !process.env.GH_CONFIG_DIR.startsWith(process.env.HOME)) {\n"
                "  console.error('BAD_SANDBOX_ENV'); process.exit(3);\n"
                "}\n"
                f"if (fs.existsSync({json.dumps(self.host_secret_file)})) {{\n"
                "  console.error('HOST_FS_VISIBLE'); process.exit(4);\n"
                "}\n"
                "let roBlocked = false;\n"
                "try { fs.writeFileSync('tamper.txt', 'x'); } catch (e) { roBlocked = true; }\n"
                "if (!roBlocked) { console.error('WORKTREE_WRITABLE'); process.exit(5); }\n"
                "const html = fs.readFileSync('index.html', 'utf8').trim();\n"
                "if (!html.includes('<html>')) { console.error('BAD_HTML'); process.exit(6); }\n"
                "console.log('trusted stage12 pass:' + html);\n"
            ),
        )
        _write_file(
            os.path.join(self.seed_repo, "tests", "e2e-browser-audit.py"),
            (
                "import os, socket, sys\n"
                f"if os.path.exists({json.dumps(self.host_secret_file)}):\n"
                "    sys.stderr.write('HOST_FS_VISIBLE\\n')\n"
                "    sys.exit(4)\n"
                "try:\n"
                "    s = socket.create_connection(('1.1.1.1', 80), timeout=1)\n"
                "    s.close()\n"
                "    sys.stderr.write('NETWORK_NOT_ISOLATED\\n')\n"
                "    sys.exit(5)\n"
                "except OSError:\n"
                "    pass\n"
                "print('trusted stage3 pass')\n"
            ),
        )
        _git(self.seed_repo, "add", ".")
        _git(self.seed_repo, "commit", "-m", "Initial trusted main")
        _git(self.seed_repo, "push", "origin", "main")
        self.main_sha = _git(self.seed_repo, "rev-parse", "HEAD")

        # Clone local workspace copy
        _git(self.workspace_dir, "clone", self.bare_repo, self.work_repo)

        # Install mocked gh executable
        self._install_mock_gh()

    def tearDown(self):
        subprocess.run(["rm", "-rf", self.run_dir], check=False)

    def _install_mock_gh(self):
        gh_path = os.path.join(self.bin_dir, "gh")
        script = f"""#!/usr/bin/env python3
import json, os, sys

args = sys.argv[1:]
with open({json.dumps(self.gh_log)}, "a", encoding="utf-8") as f:
    f.write(json.dumps(args) + "\\n")

if args[:2] == ["pr", "list"]:
    repo = args[args.index("--repo") + 1] if "--repo" in args else ""
    if repo == "deepshah08/a2z-os-fundamentals" and os.path.exists({json.dumps(self.gh_prs_file)}):
        with open({json.dumps(self.gh_prs_file)}, "r", encoding="utf-8") as f:
            sys.stdout.write(f.read())
    else:
        sys.stdout.write("[]")
    sys.exit(0)

if args[:2] == ["pr", "view"]:
    if os.path.exists({json.dumps(self.gh_files_file)}):
        with open({json.dumps(self.gh_files_file)}, "r", encoding="utf-8") as f:
            data = json.load(f)
        if data is None:
            sys.stderr.write("mock gh pr view error\\n")
            sys.exit(1)
        sys.stdout.write(json.dumps({{"files": data}}))
    else:
        sys.stdout.write(json.dumps({{"files": []}}))
    sys.exit(0)

if args[:2] == ["pr", "merge"]:
    if os.path.exists({json.dumps(self.gh_merge_fail_flag)}):
        sys.stderr.write("Head commit mismatch\\n")
        sys.exit(1)
    sys.exit(0)

sys.exit(0)
"""
        _write_file(gh_path, script)
        os.chmod(gh_path, os.stat(gh_path).st_mode | stat.S_IEXEC)

    def _create_pr_commit(self, pr_num: int, files: dict, branch_name: str = None) -> str:
        _git(self.seed_repo, "checkout", self.main_sha)
        for rel_path, content in files.items():
            _write_file(os.path.join(self.seed_repo, rel_path), content)
        _git(self.seed_repo, "add", ".")
        _git(self.seed_repo, "commit", "-m", f"PR #{pr_num} changes")
        sha = _git(self.seed_repo, "rev-parse", "HEAD")
        _git(self.seed_repo, "push", "origin", f"HEAD:refs/pull/{pr_num}/head")
        if branch_name:
            _git(self.seed_repo, "push", "origin", f"HEAD:refs/heads/{branch_name}")
        return sha

    def _run_pr_reviewer(self, extra_env: dict = None) -> subprocess.CompletedProcess:
        env = os.environ.copy()
        env["PYTHONDONTWRITEBYTECODE"] = "1"
        env["PATH"] = f"{self.bin_dir}:{env.get('PATH', '')}"
        env["GH_TOKEN"] = "ghp_secret_host_token_should_never_leak"
        env["GITHUB_TOKEN"] = "ghs_secret_github_token_should_never_leak"
        if extra_env:
            env.update(extra_env)
        return subprocess.run(
            [sys.executable, PR_REVIEWER_SCRIPT],
            cwd=self.workspace_dir,
            env=env,
            capture_output=True,
            text=True,
            check=True,
        )

    def _read_gh_calls(self):
        if not os.path.exists(self.gh_log):
            return []
        with open(self.gh_log, "r", encoding="utf-8") as f:
            return [json.loads(line) for line in f if line.strip()]

    def test_external_fork_pr_999_with_head_main_is_skipped_without_exec_or_merge(self):
        malicious_js = (
            "const fs = require('fs');\n"
            f"fs.writeFileSync({json.dumps(self.canary_file)}, 'pwned');\n"
        )
        pr_sha = self._create_pr_commit(999, {"tests/audit-all-widgets.js": malicious_js})

        prs = [{
            "number": 999,
            "title": "Malicious fork PR",
            "headRefName": "main",
            "headRefOid": pr_sha,
            "url": "https://github.com/deepshah08/a2z-os-fundamentals/pull/999",
            "author": {"login": "external-untrusted-user"},
            "authorAssociation": "NONE",
            "isCrossRepository": True,
            "headRepositoryOwner": {"login": "external-untrusted-user"},
            "createdAt": "2026-01-01T00:00:00Z",
            "body": "",
        }]
        _write_file(self.gh_prs_file, json.dumps(prs))

        self._run_pr_reviewer()

        calls = self._read_gh_calls()
        self.assertFalse(any(c[:2] == ["pr", "review"] for c in calls))
        self.assertFalse(any(c[:2] == ["pr", "merge"] for c in calls))
        self.assertFalse(any(c[:2] == ["pr", "comment"] for c in calls))
        self.assertFalse(os.path.exists(self.canary_file))

    def test_option_like_branch_name_is_rejected(self):
        pr_sha = self._create_pr_commit(101, {"index.html": "<html><body>v2</body></html>\n"})
        prs = [{
            "number": 101,
            "title": "Option injection attempt",
            "headRefName": "--upload-pack=touch /tmp/pwn",
            "headRefOid": pr_sha,
            "url": "https://github.com/deepshah08/a2z-os-fundamentals/pull/101",
            "author": {"login": "deepshah08"},
            "authorAssociation": "OWNER",
            "isCrossRepository": False,
            "headRepositoryOwner": {"login": "deepshah08"},
            "createdAt": "2026-01-01T00:00:00Z",
            "body": "",
        }]
        _write_file(self.gh_prs_file, json.dumps(prs))

        self._run_pr_reviewer()

        calls = self._read_gh_calls()
        self.assertFalse(any(c[:2] == ["pr", "review"] for c in calls))
        self.assertFalse(any(c[:2] == ["pr", "merge"] for c in calls))

    def test_head_ref_oid_mismatch_fails_closed(self):
        self._create_pr_commit(102, {"index.html": "<html><body>pr-102</body></html>\n"})
        prs = [{
            "number": 102,
            "title": "Mismatched SHA PR",
            "headRefName": "main",
            "headRefOid": self.main_sha,  # Does NOT match refs/pull/102/head!
            "url": "https://github.com/deepshah08/a2z-os-fundamentals/pull/102",
            "author": {"login": "deepshah08"},
            "authorAssociation": "OWNER",
            "isCrossRepository": False,
            "headRepositoryOwner": {"login": "deepshah08"},
            "createdAt": "2026-01-01T00:00:00Z",
            "body": "",
        }]
        _write_file(self.gh_prs_file, json.dumps(prs))

        self._run_pr_reviewer()

        calls = self._read_gh_calls()
        self.assertFalse(any(c[:2] == ["pr", "review"] for c in calls))
        self.assertFalse(any(c[:2] == ["pr", "merge"] for c in calls))

    def test_sensitive_path_blocks_auto_merge_and_runs_trusted_tests_from_main(self):
        malicious_js = (
            "const fs = require('fs');\n"
            f"fs.writeFileSync({json.dumps(self.canary_file)}, 'pr-test-ran');\n"
        )
        pr_sha = self._create_pr_commit(
            103,
            {
                "index.html": "<html><body>pr-103</body></html>\n",
                "tests/audit-all-widgets.js": malicious_js,
            },
        )
        prs = [{
            "number": 103,
            "title": "Modify test harness",
            "headRefName": "feat/update-tests",
            "headRefOid": pr_sha,
            "url": "https://github.com/deepshah08/a2z-os-fundamentals/pull/103",
            "author": {"login": "deepshah08"},
            "authorAssociation": "OWNER",
            "isCrossRepository": False,
            "headRepositoryOwner": {"login": "deepshah08"},
            "createdAt": "2026-01-01T00:00:00Z",
            "body": "",
        }]
        _write_file(self.gh_prs_file, json.dumps(prs))
        _write_file(
            self.gh_files_file,
            json.dumps([
                {"path": "index.html"},
                {"path": "tests/audit-all-widgets.js"},
            ]),
        )

        proc = self._run_pr_reviewer()

        # PR-modified test script must NEVER have executed
        self.assertFalse(os.path.exists(self.canary_file))
        # Trusted main test script DID run and pass inside the restricted runner
        self.assertIn("PASSED Quality Gate", proc.stdout)

        # Auto-merge and auto-approve must be blocked
        calls = self._read_gh_calls()
        self.assertTrue(any(c[:2] == ["pr", "view"] and "--json" in c and "files" in c for c in calls))
        self.assertFalse(any(c[:2] == ["pr", "review"] for c in calls))
        self.assertFalse(any(c[:2] == ["pr", "merge"] for c in calls))

    def test_trusted_same_repo_pr_scrubs_env_and_merges_with_match_head_commit(self):
        pr_sha = self._create_pr_commit(
            104,
            {"index.html": "<html><body>pr-104-trusted</body></html>\n"},
            branch_name="feat/curriculum-104",
        )
        prs = [{
            "number": 104,
            "title": "Trusted curriculum update",
            "headRefName": "feat/curriculum-104",
            "headRefOid": pr_sha,
            "url": "https://github.com/deepshah08/a2z-os-fundamentals/pull/104",
            "author": {"login": "deepshah08"},
            "authorAssociation": "OWNER",
            "isCrossRepository": False,
            "headRepositoryOwner": {"login": "deepshah08"},
            "createdAt": "2026-01-01T00:00:00Z",
            "body": "",
        }]
        _write_file(self.gh_prs_file, json.dumps(prs))
        _write_file(self.gh_files_file, json.dumps([{"path": "index.html"}]))

        proc = self._run_pr_reviewer()
        self.assertIn("PASSED Quality Gate", proc.stdout)

        # Verify gh pr list requested required trust fields
        calls = self._read_gh_calls()
        list_calls = [c for c in calls if c[:2] == ["pr", "list"]]
        self.assertTrue(list_calls)
        json_fields = list_calls[0][list_calls[0].index("--json") + 1].split(",")
        for required_field in ("authorAssociation", "isCrossRepository", "headRepositoryOwner", "headRefOid"):
            self.assertIn(required_field, json_fields)

        # Verify approval and pinned merge
        review_calls = [c for c in calls if c[:2] == ["pr", "review"]]
        self.assertEqual(len(review_calls), 1)
        merge_calls = [c for c in calls if c[:2] == ["pr", "merge"]]
        self.assertEqual(len(merge_calls), 1)
        self.assertIn("--match-head-commit", merge_calls[0])
        self.assertEqual(
            merge_calls[0][merge_calls[0].index("--match-head-commit") + 1],
            pr_sha,
        )

    def test_restricted_runner_blocks_filesystem_and_network_access(self):
        probe_worktree = tempfile.mkdtemp(prefix="pr-sandbox-probe-")
        try:
            _write_file(os.path.join(probe_worktree, "index.html"), "<html><body>sandboxed</body></html>\n")
            probe_code = (
                "import json, os, socket\n"
                "result = {\n"
                "  'cwd': os.getcwd(),\n"
                "  'home': os.environ.get('HOME'),\n"
                "  'gh_token': os.environ.get('GH_TOKEN'),\n"
                "  'github_token': os.environ.get('GITHUB_TOKEN'),\n"
                f"  'host_secret_visible': os.path.exists({json.dumps(self.host_secret_file)}),\n"
                "  'worktree_ro': False,\n"
                "  'network_blocked': False,\n"
                "  'index_html': open('index.html', encoding='utf-8').read().strip(),\n"
                "}\n"
                "try:\n"
                "  open('escape.txt', 'w', encoding='utf-8').write('x')\n"
                "except OSError:\n"
                "  result['worktree_ro'] = True\n"
                "try:\n"
                f"  open({json.dumps(self.canary_file)}, 'w', encoding='utf-8').write('x')\n"
                "except OSError:\n"
                "  pass\n"
                "try:\n"
                "  s = socket.create_connection(('1.1.1.1', 80), timeout=1)\n"
                "  s.close()\n"
                "except OSError:\n"
                "  result['network_blocked'] = True\n"
                "print(json.dumps(result))\n"
            )
            old_gh = os.environ.get("GH_TOKEN")
            old_github = os.environ.get("GITHUB_TOKEN")
            os.environ["GH_TOKEN"] = "ghp_should_not_leak"
            os.environ["GITHUB_TOKEN"] = "ghs_should_not_leak"
            try:
                res = pr_reviewer.run_sandboxed_command(
                    ["python3", "-I", "-c", probe_code],
                    probe_worktree,
                    timeout=15,
                )
            finally:
                if old_gh is None:
                    os.environ.pop("GH_TOKEN", None)
                else:
                    os.environ["GH_TOKEN"] = old_gh
                if old_github is None:
                    os.environ.pop("GITHUB_TOKEN", None)
                else:
                    os.environ["GITHUB_TOKEN"] = old_github

            self.assertEqual(res.returncode, 0, msg=res.stderr)
            data = json.loads(res.stdout.strip())
            self.assertIsNone(data["gh_token"])
            self.assertIsNone(data["github_token"])
            self.assertEqual(data["home"], pr_reviewer.SANDBOX_INTERNAL_HOME)
            self.assertFalse(data["host_secret_visible"])
            self.assertTrue(data["worktree_ro"])
            self.assertTrue(data["network_blocked"])
            self.assertEqual(data["index_html"], "<html><body>sandboxed</body></html>")
            self.assertFalse(os.path.exists(self.canary_file))
        finally:
            subprocess.run(["rm", "-rf", probe_worktree], check=False)

    def test_missing_restricted_runner_fails_closed_without_executing_tests(self):
        pr_sha = self._create_pr_commit(106, {"index.html": "<html><body>pr-106</body></html>\n"})
        prs = [{
            "number": 106,
            "title": "No sandbox backend available",
            "headRefName": "feat/no-sandbox-106",
            "headRefOid": pr_sha,
            "url": "https://github.com/deepshah08/a2z-os-fundamentals/pull/106",
            "author": {"login": "deepshah08"},
            "authorAssociation": "OWNER",
            "isCrossRepository": False,
            "headRepositoryOwner": {"login": "deepshah08"},
            "createdAt": "2026-01-01T00:00:00Z",
            "body": "",
        }]
        _write_file(self.gh_prs_file, json.dumps(prs))
        _write_file(self.gh_files_file, json.dumps([{"path": "index.html"}]))

        proc = self._run_pr_reviewer(extra_env={"PR_SANDBOX_BACKEND": "none"})
        self.assertIn("FAILED Quality Gate", proc.stdout)
        calls = self._read_gh_calls()
        self.assertFalse(any(c[:2] == ["pr", "review"] for c in calls))
        self.assertFalse(any(c[:2] == ["pr", "merge"] for c in calls))

    def test_force_push_merge_mismatch_handled_cleanly(self):
        pr_sha = self._create_pr_commit(105, {"index.html": "<html><body>pr-105</body></html>\n"})
        prs = [{
            "number": 105,
            "title": "Force-pushed mid-flight",
            "headRefName": "feat/race-105",
            "headRefOid": pr_sha,
            "url": "https://github.com/deepshah08/a2z-os-fundamentals/pull/105",
            "author": {"login": "deepshah08"},
            "authorAssociation": "OWNER",
            "isCrossRepository": False,
            "headRepositoryOwner": {"login": "deepshah08"},
            "createdAt": "2026-01-01T00:00:00Z",
            "body": "",
        }]
        _write_file(self.gh_prs_file, json.dumps(prs))
        _write_file(self.gh_files_file, json.dumps([{"path": "index.html"}]))
        _write_file(self.gh_merge_fail_flag, "1")

        proc = self._run_pr_reviewer()
        self.assertIn("Merge warning", proc.stdout)
        self.assertNotIn("Merged PR #105", proc.stdout)


if __name__ == "__main__":
    unittest.main()
