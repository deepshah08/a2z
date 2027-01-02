#!/usr/bin/env python3
"""Regression tests for tests/e2e-browser-audit.py (stdlib unittest only)."""

import concurrent.futures
import contextlib
import importlib.util
import io
import json
import os
import subprocess
import tempfile
import threading
import unittest
from pathlib import Path
from unittest import mock


AUDIT_SCRIPT_PATH = Path(__file__).resolve().parent / "e2e-browser-audit.py"


def load_audit_module():
    spec = importlib.util.spec_from_file_location("e2e_browser_audit", AUDIT_SCRIPT_PATH)
    module = importlib.util.module_from_spec(spec)
    assert spec.loader is not None
    spec.loader.exec_module(module)
    return module


audit = load_audit_module()


def _extract_flag_value(cmd, prefix):
    for arg in cmd:
        if arg.startswith(prefix):
            return arg[len(prefix):]
    return None


def _make_valid_dom():
    return (
        "<!doctype html><html><body>"
        '<span class="katex">x</span>'
        '<canvas width="200" height="100"></canvas>'
        '<div class="seg-track"><button aria-pressed="true">A</button></div>'
        '<label for="ctrl-1">Rate</label><input id="ctrl-1" type="range">'
        '<output for="ctrl-1">1</output>'
        "</body></html>"
    )


def _make_mobile_dom(results):
    return f'<html><body><div id="MOBILE_AUDIT">{json.dumps(results)}</div></body></html>'


class TestWorkersCliAndResolution(unittest.TestCase):
    def test_parse_args_default_workers_is_none(self):
        args = audit.parse_args([])
        self.assertIsNone(args.workers)
        self.assertFalse(args.strict)
        self.assertEqual(args.pages, [])

    def test_parse_args_accepts_positive_workers(self):
        args = audit.parse_args(["--strict", "--workers", "3", "a.html", "b.html"])
        self.assertTrue(args.strict)
        self.assertEqual(args.workers, 3)
        self.assertEqual(args.pages, ["a.html", "b.html"])

    def test_parse_args_rejects_zero_negative_and_non_integer_workers(self):
        for bad_value in ("0", "-1", "-5", "abc"):
            with self.subTest(bad_value=bad_value):
                stderr = io.StringIO()
                with contextlib.redirect_stderr(stderr), self.assertRaises(SystemExit) as ctx:
                    audit.parse_args(["--workers", bad_value])
                self.assertEqual(ctx.exception.code, 2)

    def test_resolve_worker_count_bounds_default(self):
        with mock.patch.object(audit.os, "cpu_count", return_value=16):
            self.assertEqual(audit.resolve_worker_count(None, 10), 4)
            self.assertEqual(audit.resolve_worker_count(None, 2), 2)
            self.assertEqual(audit.resolve_worker_count(None, 1), 1)
            self.assertEqual(audit.resolve_worker_count(None, 0), 1)
        with mock.patch.object(audit.os, "cpu_count", return_value=2):
            self.assertEqual(audit.resolve_worker_count(None, 10), 2)
        with mock.patch.object(audit.os, "cpu_count", return_value=None):
            self.assertEqual(audit.resolve_worker_count(None, 10), 1)

    def test_resolve_worker_count_clamps_explicit_workers_to_page_count(self):
        self.assertEqual(audit.resolve_worker_count(4, 1), 1)
        self.assertEqual(audit.resolve_worker_count(4, 3), 3)
        self.assertEqual(audit.resolve_worker_count(2, 10), 2)


class TestBatchedMobileViewports(unittest.TestCase):
    def test_check_mobile_viewports_uses_single_chrome_launch_and_preserves_messages(self):
        seen_cmds = []
        seen_wrappers = []
        seen_profiles = []

        def fake_run(cmd, capture_output, text, timeout):
            seen_cmds.append(cmd)
            profile_dir = _extract_flag_value(cmd, "--user-data-dir=")
            self.assertIsNotNone(profile_dir)
            self.assertTrue(os.path.isdir(profile_dir))
            seen_profiles.append(profile_dir)

            wrapper_uri = cmd[-1]
            self.assertTrue(wrapper_uri.startswith("file://"))
            wrapper_path = wrapper_uri[len("file://"):]
            self.assertTrue(os.path.exists(wrapper_path))
            wrapper_html = Path(wrapper_path).read_text(encoding="utf-8")
            self.assertIn("width:393px;height:852px", wrapper_html)
            self.assertIn("width:448px;height:996px", wrapper_html)
            seen_wrappers.append(wrapper_path)

            payload = [
                {"name": "iPhone 15", "width": 393, "height": 852, "iw": 393, "sw": 393, "hasOverflow": False, "uncontainedCount": 0, "uncontained": []},
                {"name": "Pixel 9 Pro XL", "width": 448, "height": 996, "iw": 448, "sw": 448, "hasOverflow": False, "uncontainedCount": 0, "uncontained": []},
            ]
            return subprocess.CompletedProcess(cmd, 0, stdout=_make_mobile_dom(payload), stderr="")

        with mock.patch.object(audit.subprocess, "run", side_effect=fake_run):
            passed, lines = audit.check_mobile_viewports("/usr/bin/google-chrome", "/tmp/page.html")

        self.assertTrue(passed)
        self.assertEqual(len(seen_cmds), 1)
        self.assertEqual(
            lines,
            [
                "  ✅ iPhone 15 Viewport (393x852): Zero horizontal blowout, 100% contained",
                "  ✅ Pixel 9 Pro XL Viewport (448x996): Zero horizontal blowout, 100% contained",
            ],
        )
        self.assertFalse(os.path.exists(seen_wrappers[0]))
        self.assertFalse(os.path.exists(seen_profiles[0]))

    def test_check_mobile_viewports_detects_overflow_on_second_device(self):
        overflow_entry = {
            "name": "Pixel 9 Pro XL",
            "width": 448,
            "height": 996,
            "iw": 448,
            "sw": 510,
            "hasOverflow": True,
            "uncontainedCount": 1,
            "uncontained": [{"tag": "DIV", "cls": "wide", "right": 510}],
        }
        payload = [
            {"name": "iPhone 15", "width": 393, "height": 852, "iw": 393, "sw": 393, "hasOverflow": False, "uncontainedCount": 0, "uncontained": []},
            overflow_entry,
        ]
        res = subprocess.CompletedProcess([], 0, stdout=_make_mobile_dom(payload), stderr="")
        with mock.patch.object(audit.subprocess, "run", return_value=res):
            passed, lines = audit.check_mobile_viewports("/usr/bin/google-chrome", "/tmp/page.html")

        self.assertFalse(passed)
        self.assertEqual(len(lines), 2)
        self.assertEqual(lines[0], "  ✅ iPhone 15 Viewport (393x852): Zero horizontal blowout, 100% contained")
        self.assertEqual(lines[1], f"❌ FAIL: Pixel 9 Pro XL horizontal overflow detected: {overflow_entry}")

    def test_check_mobile_viewports_reports_device_error(self):
        payload = [
            {"name": "iPhone 15", "width": 393, "height": 852, "error": "Blocked a frame"},
            {"name": "Pixel 9 Pro XL", "width": 448, "height": 996, "iw": 448, "sw": 448, "hasOverflow": False, "uncontainedCount": 0, "uncontained": []},
        ]
        res = subprocess.CompletedProcess([], 0, stdout=_make_mobile_dom(payload), stderr="")
        with mock.patch.object(audit.subprocess, "run", return_value=res):
            passed, lines = audit.check_mobile_viewports("/usr/bin/google-chrome", "/tmp/page.html")

        self.assertFalse(passed)
        self.assertEqual(lines[0], "❌ FAIL: iPhone 15 audit error: Blocked a frame")
        self.assertEqual(lines[1], "  ✅ Pixel 9 Pro XL Viewport (448x996): Zero horizontal blowout, 100% contained")

    def test_check_mobile_viewports_cleans_up_on_timeout(self):
        seen_wrappers = []
        seen_profiles = []

        def fake_timeout(cmd, capture_output, text, timeout):
            seen_profiles.append(_extract_flag_value(cmd, "--user-data-dir="))
            seen_wrappers.append(cmd[-1][len("file://"):])
            raise subprocess.TimeoutExpired(cmd=cmd, timeout=timeout)

        with mock.patch.object(audit.subprocess, "run", side_effect=fake_timeout):
            passed, lines = audit.check_mobile_viewports("/usr/bin/google-chrome", "/tmp/page.html")

        self.assertFalse(passed)
        self.assertEqual(
            lines,
            [
                "❌ FAIL: iPhone 15 mobile audit timed out",
                "❌ FAIL: Pixel 9 Pro XL mobile audit timed out",
            ],
        )
        self.assertFalse(os.path.exists(seen_wrappers[0]))
        self.assertFalse(os.path.exists(seen_profiles[0]))


class TestParallelRunAuditAndCleanup(unittest.TestCase):
    def setUp(self):
        self.tmpdir = tempfile.TemporaryDirectory(prefix="test-e2e-audit-")
        self.addCleanup(self.tmpdir.cleanup)

    def _create_html_page(self, name):
        path = Path(self.tmpdir.name) / name
        path.write_text("<!doctype html><html><body>$$x+1$$</body></html>", encoding="utf-8")
        return str(path)

    def _make_fake_chrome_run(self, *, barrier=None, fail_dom_for=None, timeout_dom_for=None, record=None, screenshot_bytes=40000):
        lock = threading.Lock()

        def fake_run(cmd, capture_output, text, timeout):
            profile_dir = _extract_flag_value(cmd, "--user-data-dir=")
            self.assertIsNotNone(profile_dir)
            self.assertTrue(os.path.isdir(profile_dir))

            shot_path = _extract_flag_value(cmd, "--screenshot=")
            target_uri = cmd[-1]
            target_path = target_uri[len("file://"):]

            if record is not None:
                with lock:
                    record["profiles"].append(profile_dir)
                    record["cmds"].append(cmd)
                    if shot_path:
                        record["screenshots"].append(shot_path)
                    elif os.path.basename(target_path).startswith("e2e-mobile-"):
                        record["wrappers"].append(target_path)

            if shot_path:
                Path(shot_path).write_bytes(b"\x89PNG" + b"0" * screenshot_bytes)
                return subprocess.CompletedProcess(cmd, 0, stdout="", stderr="")

            if os.path.basename(target_path).startswith("e2e-mobile-"):
                payload = [
                    {"name": "iPhone 15", "width": 393, "height": 852, "iw": 393, "sw": 393, "hasOverflow": False, "uncontainedCount": 0, "uncontained": []},
                    {"name": "Pixel 9 Pro XL", "width": 448, "height": 996, "iw": 448, "sw": 448, "hasOverflow": False, "uncontainedCount": 0, "uncontained": []},
                ]
                return subprocess.CompletedProcess(cmd, 0, stdout=_make_mobile_dom(payload), stderr="")

            if barrier is not None:
                barrier.wait(timeout=5)

            if timeout_dom_for and target_path == timeout_dom_for:
                raise subprocess.TimeoutExpired(cmd=cmd, timeout=timeout)

            if fail_dom_for and target_path == fail_dom_for:
                return subprocess.CompletedProcess(cmd, 1, stdout="", stderr="chrome crashed")

            return subprocess.CompletedProcess(cmd, 0, stdout=_make_valid_dom(), stderr="")

        return fake_run

    def test_single_page_and_workers_1_skip_thread_pool(self):
        p1 = self._create_html_page("p1.html")
        p2 = self._create_html_page("p2.html")
        record = {"profiles": [], "cmds": [], "screenshots": [], "wrappers": []}
        fake_run = self._make_fake_chrome_run(record=record)

        with (
            mock.patch.object(audit, "find_chrome", return_value="/usr/bin/google-chrome"),
            mock.patch.object(audit.subprocess, "run", side_effect=fake_run),
            mock.patch.object(concurrent.futures, "ThreadPoolExecutor", side_effect=AssertionError("ThreadPoolExecutor should not be used")),
        ):
            out1 = io.StringIO()
            with contextlib.redirect_stdout(out1):
                rc1 = audit.run_audit(["--strict", "--workers", "4", p1])
            self.assertEqual(rc1, 0)
            self.assertEqual(len(record["cmds"]), 3)  # dump-dom + screenshot + batched mobile

            out2 = io.StringIO()
            with contextlib.redirect_stdout(out2):
                rc2 = audit.run_audit(["--strict", "--workers", "1", p1, p2])
            self.assertEqual(rc2, 0)
            self.assertEqual(len(record["cmds"]), 9)  # 3 + 6

    def test_parallel_run_audit_overlaps_pages_and_uses_three_launches_per_page(self):
        p1 = self._create_html_page("page-a.html")
        p2 = self._create_html_page("page-b.html")
        record = {"profiles": [], "cmds": [], "screenshots": [], "wrappers": []}
        # Barrier(2) only releases when both pages enter --dump-dom concurrently.
        barrier = threading.Barrier(2)
        fake_run = self._make_fake_chrome_run(barrier=barrier, record=record)

        stdout = io.StringIO()
        with (
            mock.patch.object(audit, "find_chrome", return_value="/usr/bin/google-chrome"),
            mock.patch.object(audit.subprocess, "run", side_effect=fake_run),
            contextlib.redirect_stdout(stdout),
        ):
            rc = audit.run_audit(["--strict", "--workers", "2", p1, p2])

        self.assertEqual(rc, 0)
        self.assertEqual(len(record["cmds"]), 6)
        self.assertEqual(len(record["wrappers"]), 2)
        self.assertEqual(len(set(record["profiles"])), 6)
        for path in record["profiles"] + record["screenshots"] + record["wrappers"]:
            self.assertFalse(os.path.exists(path), f"Temp artifact was not cleaned up: {path}")

    def test_parallel_run_audit_preserves_deterministic_output_order(self):
        pages = [self._create_html_page(f"page-{i}.html") for i in range(3)]
        release_first = threading.Event()
        second_done = threading.Event()

        def fake_audit_page(chrome, html_path, strict=False):
            if html_path == pages[0]:
                # Wait until a later page has already completed before finishing.
                self.assertTrue(release_first.wait(timeout=5))
            elif html_path == pages[1]:
                second_done.set()
                release_first.set()
            return True, [f"  📄 Target File:   {html_path}", "  ✅ OK", ""]

        stdout = io.StringIO()
        with (
            mock.patch.object(audit, "find_chrome", return_value="/usr/bin/google-chrome"),
            mock.patch.object(audit, "audit_page", side_effect=fake_audit_page),
            contextlib.redirect_stdout(stdout),
        ):
            rc = audit.run_audit(["--workers", "3", *pages])

        self.assertEqual(rc, 0)
        self.assertTrue(second_done.is_set())
        output = stdout.getvalue()
        positions = [output.index(f"Target File:   {p}") for p in pages]
        self.assertEqual(positions, sorted(positions))

    def test_worker_failures_timeout_nonzero_and_missing_file_clean_up_and_return_1(self):
        ok_page = self._create_html_page("ok.html")
        timeout_page = self._create_html_page("timeout.html")
        crash_page = self._create_html_page("crash.html")
        missing_page = os.path.join(self.tmpdir.name, "missing.html")

        record = {"profiles": [], "cmds": [], "screenshots": [], "wrappers": []}
        fake_run = self._make_fake_chrome_run(
            fail_dom_for=crash_page,
            timeout_dom_for=timeout_page,
            record=record,
        )

        stdout = io.StringIO()
        with (
            mock.patch.object(audit, "find_chrome", return_value="/usr/bin/google-chrome"),
            mock.patch.object(audit.subprocess, "run", side_effect=fake_run),
            contextlib.redirect_stdout(stdout),
        ):
            rc = audit.run_audit(["--strict", "--workers", "4", ok_page, timeout_page, crash_page, missing_page])

        self.assertEqual(rc, 1)
        output = stdout.getvalue()
        self.assertIn(f"Target File:   {ok_page}", output)
        self.assertIn(f"Headless Chrome timed out while loading {timeout_page}", output)
        self.assertIn("Chrome exited with non-zero status code: 1", output)
        self.assertIn(f"HTML file not found at {missing_page}", output)
        self.assertIn("3 of 4 page(s) failed audit", output)
        for path in record["profiles"] + record["screenshots"] + record["wrappers"]:
            self.assertFalse(os.path.exists(path), f"Temp artifact was not cleaned up: {path}")

    def test_strict_exit_codes_for_missing_chrome_and_truncated_screenshot(self):
        page = self._create_html_page("strict.html")

        with mock.patch.object(audit, "find_chrome", return_value=None):
            with mock.patch.dict(os.environ, {"CI": ""}, clear=False):
                with contextlib.redirect_stdout(io.StringIO()):
                    self.assertEqual(audit.run_audit([page]), 0)
                    self.assertEqual(audit.run_audit(["--strict", page]), 1)
            with mock.patch.dict(os.environ, {"CI": "true"}, clear=False):
                with contextlib.redirect_stdout(io.StringIO()):
                    self.assertEqual(audit.run_audit([page]), 1)

        fake_small_shot = self._make_fake_chrome_run(screenshot_bytes=100)
        with (
            mock.patch.object(audit, "find_chrome", return_value="/usr/bin/google-chrome"),
            mock.patch.object(audit.subprocess, "run", side_effect=fake_small_shot),
            mock.patch.dict(os.environ, {"CI": ""}, clear=False),
        ):
            with contextlib.redirect_stdout(io.StringIO()):
                self.assertEqual(audit.run_audit([page]), 0)
                self.assertEqual(audit.run_audit(["--strict", page]), 1)


if __name__ == "__main__":
    unittest.main()
