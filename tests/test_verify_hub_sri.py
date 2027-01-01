#!/usr/bin/env python3
"""Unit tests for SRI validation in tests/verify_hub.py."""

from __future__ import annotations

import base64
import hashlib
import pathlib
import sys
import unittest

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parent))
import verify_hub


def _make_sri(algo: str, payload: bytes) -> str:
    digest = hashlib.new(algo, payload).digest()
    return f"{algo}-{base64.b64encode(digest).decode('ascii')}"


class TestVerifyHubSRI(unittest.TestCase):
    def test_valid_sha256_sha384_sha512_tokens(self) -> None:
        for algo, expected_len in (("sha256", 32), ("sha384", 48), ("sha512", 64)):
            token = _make_sri(algo, b"hello katex")
            parsed, errors = verify_hub.parse_sri_tokens(token)
            self.assertEqual(errors, [])
            self.assertEqual(len(parsed), 1)
            self.assertEqual(parsed[0][0], algo)
            self.assertEqual(len(parsed[0][1]), expected_len)

    def test_rejects_short_or_corrupted_digest_length(self) -> None:
        # Valid base64 (3 bytes) but wrong length for SHA-384 (expects 48 bytes)
        short_sha384 = "sha384-AAAA"
        _, errors = verify_hub.parse_sri_tokens(short_sha384)
        self.assertEqual(len(errors), 1)
        self.assertIn("invalid sha384 digest length", errors[0])

        # 32-byte digest labeled as sha384 must fail
        sha256_bytes_as_sha384 = "sha384-" + base64.b64encode(b"\x00" * 32).decode("ascii")
        _, errors = verify_hub.parse_sri_tokens(sha256_bytes_as_sha384)
        self.assertEqual(len(errors), 1)
        self.assertIn("invalid sha384 digest length", errors[0])

    def test_rejects_malformed_and_non_canonical_base64(self) -> None:
        # Invalid base64 length (not a multiple of 4)
        _, errors = verify_hub.parse_sri_tokens("sha384-abc")
        self.assertEqual(len(errors), 1)
        self.assertIn("invalid base64", errors[0])

        # Non-canonical trailing bits in base64 padding (sha256 has 32 bytes -> 43 chars + '=';
        # changing the 43rd char's unused bottom 2 bits makes b64encode(b64decode(s)) != s)
        valid_sha256 = _make_sri("sha256", b"test").split("-", 1)[1]
        # Flip the lowest bit of the last base64 digit before '='
        alphabet = "ABCDEFGHIJKLMNOPQRSTUVWXYZabcdefghijklmnopqrstuvwxyz0123456789+/"
        idx = alphabet.index(valid_sha256[-2])
        corrupted_char = alphabet[idx ^ 1]
        non_canonical = f"sha256-{valid_sha256[:-2]}{corrupted_char}="
        _, errors = verify_hub.parse_sri_tokens(non_canonical)
        self.assertEqual(len(errors), 1)
        self.assertIn("non-canonical base64", errors[0])

    def test_detects_mismatched_pinned_katex_digest(self) -> None:
        wrong_valid_sha384 = _make_sri("sha384", b"tampered katex payload")
        html = (
            '<script defer src="https://cdn.jsdelivr.net/npm/katex@0.16.11/dist/katex.min.js" '
            f'integrity="{wrong_valid_sha384}" crossorigin="anonymous"></script>'
        )
        errors = verify_hub.check_external_sri(html, "test.html")
        self.assertEqual(len(errors), 1)
        self.assertIn("SRI DIGEST MISMATCH", errors[0])

    def test_allows_legitimate_non_cdn_external_scripts_without_sri(self) -> None:
        html = (
            '<link rel="stylesheet" href="https://fonts.googleapis.com/css2?family=Inter">'
            '<script defer src="https://plausible.io/js/script.js"></script>'
        )
        errors = verify_hub.check_external_sri(html, "test.html")
        self.assertEqual(errors, [])

    def test_validates_non_cdn_external_script_when_integrity_is_declared(self) -> None:
        html = '<script src="https://example.com/app.js" integrity="sha384-AAAA"></script>'
        errors = verify_hub.check_external_sri(html, "test.html")
        self.assertEqual(len(errors), 2)
        self.assertTrue(any("invalid sha384 digest length" in e for e in errors))
        self.assertTrue(any('MISSING crossorigin="anonymous"' in e for e in errors))

    def test_requires_sri_and_crossorigin_on_static_cdn_scripts_and_stylesheets(self) -> None:
        html = (
            '<script src="https://unpkg.com/foo@1.0.0/index.js"></script>'
            '<link rel="stylesheet" href="https://cdnjs.cloudflare.com/ajax/libs/foo/1.0/foo.min.css">'
        )
        errors = verify_hub.check_external_sri(html, "test.html")
        self.assertEqual(len(errors), 4)
        self.assertEqual(sum("MISSING SRI INTEGRITY" in e for e in errors), 2)
        self.assertEqual(sum('MISSING crossorigin="anonymous"' in e for e in errors), 2)

    def test_verify_cdn_compares_actual_response_bytes(self) -> None:
        url = "https://unpkg.com/example@1.0.0/lib.js"
        payload = b"console.log('verified');"
        good_sri = _make_sri("sha384", payload)
        bad_sri = _make_sri("sha384", b"console.log('corrupted');")

        good_html = f'<script src="{url}" integrity="{good_sri}" crossorigin="anonymous"></script>'
        bad_html = f'<script src="{url}" integrity="{bad_sri}" crossorigin="anonymous"></script>'

        cache = {url: payload}
        self.assertEqual(
            verify_hub.check_external_sri(good_html, "good.html", verify_cdn=True, _cdn_cache=cache),
            [],
        )
        bad_errors = verify_hub.check_external_sri(
            bad_html, "bad.html", verify_cdn=True, _cdn_cache=cache
        )
        self.assertEqual(len(bad_errors), 1)
        self.assertIn("CDN SRI DIGEST MISMATCH", bad_errors[0])


if __name__ == "__main__":
    unittest.main()
