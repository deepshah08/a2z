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
        self.env_dump_file = os.path.join(self.run_dir, "env_dump.json")

        os.makedirs(self.bin_dir, exist_ok=True)
        os.makedirs(self.workspace_dir, exist_ok=True)

        # Initialize bare origin repo with default branch main
        _git(self.run_dir, "init", "--bare", "--initial-branch=main", self.bare_repo)
        _git(self.run_dir, "clone", self.bare_repo, self.seed_repo)

        # Seed trusted main branch with clean tests
        _write_file(os.path.join(self.seed_repo, "index.html"), "<html><body>v1</body></html>\n")
        _write_file(
            os.path.join(self.seed_repo, "tests", "audit-all-widgets.js"),
            (
                "const fs = require('fs');\n"
                f"fs.writeFileSync({json.dumps(self.env_dump_file)}, JSON.stringify({{\n"
                "  GH_TOKEN: process.env.GH_TOKEN || null,\n"
                "  GITHUB_TOKEN: process.env.GITHUB_TOKEN || null,\n"
                "  HOME: process.env.HOME || null,\n"
                "  XDG_CONFIG_HOME: process.env.XDG_CONFIG_HOME || null,\n"
                "  GH_CONFIG_DIR: process.env.GH_CONFIG_DIR || null,\n"
                "  indexHtml: fs.readFileSync('index.html', 'utf8').trim()\n"
                "}));\n"
                "console.log('trusted stage12 pass');\n"
            ),
        )
        _write_file(
            os.path.join(self.seed_repo, "tests", "e2e-browser-audit.py"),
            "print('trusted stage3 pass')\n",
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
        self.assertFalse(os.path.exists(self.env_dump_file))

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
        self.assertFalse(os.path.exists(self.env_dump_file))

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
        self.assertFalse(os.path.exists(self.env_dump_file))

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

        self._run_pr_reviewer()

        # PR-modified test script must NEVER have executed
        self.assertFalse(os.path.exists(self.canary_file))
        # Trusted main test script DID run against PR's index.html
        self.assertTrue(os.path.exists(self.env_dump_file))
        with open(self.env_dump_file, "r", encoding="utf-8") as f:
            dumped = json.load(f)
        self.assertEqual(dumped["indexHtml"], "<html><body>pr-103</body></html>")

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

        host_home = os.environ.get("HOME")
        self._run_pr_reviewer()

        # Verify scrubbed environment inside test subprocess
        self.assertTrue(os.path.exists(self.env_dump_file))
        with open(self.env_dump_file, "r", encoding="utf-8") as f:
            dumped = json.load(f)
        self.assertIsNone(dumped["GH_TOKEN"])
        self.assertIsNone(dumped["GITHUB_TOKEN"])
        self.assertNotEqual(dumped["HOME"], host_home)
        self.assertTrue(dumped["XDG_CONFIG_HOME"].startswith(dumped["HOME"]))
        self.assertTrue(dumped["GH_CONFIG_DIR"].startswith(dumped["HOME"]))
        self.assertEqual(dumped["indexHtml"], "<html><body>pr-104-trusted</body></html>")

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
