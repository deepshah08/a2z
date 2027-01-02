#!/usr/bin/env python3
"""Unit tests for build-time canvas accessibility validation in scripts/build_hub.py."""

from __future__ import annotations

import json
import pathlib
import sys
import tempfile
import unittest

ROOT = pathlib.Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "scripts"))

import build_hub  # noqa: E402


class TestCanvasAccessibilityValidation(unittest.TestCase):
    def _create_temp_topic(
        self,
        tmp_dir: pathlib.Path,
        slug: str,
        html_body: str,
        viz_js: str,
    ) -> list[dict]:
        topic_dir = tmp_dir / "topics" / slug
        assets_dir = topic_dir / "assets"
        assets_dir.mkdir(parents=True, exist_ok=True)
        (topic_dir / "index.html").write_text(
            f"<!doctype html><html><body>{html_body}</body></html>",
            encoding="utf-8",
        )
        (assets_dir / "viz-sample.js").write_text(viz_js, encoding="utf-8")
        return [{"slug": slug, "vizFiles": ["viz-sample.js"]}]

    def test_repository_topics_pass(self) -> None:
        manifest = json.loads((ROOT / "topics.json").read_text(encoding="utf-8"))
        build_hub.validate_canvas_accessibility(manifest["topics"], root=ROOT)

    def test_fails_when_figure_lacks_figcaption_and_label(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            tmp_path = pathlib.Path(tmp)
            topics = self._create_temp_topic(
                tmp_path,
                "demo-topic",
                '<figure data-viz="cache-sim"></figure>',
                "OS.register('cache-sim', (host) => { OS.canvas(host, { height: 220, render() {} }); });",
            )
            with self.assertRaises(ValueError) as ctx:
                build_hub.validate_canvas_accessibility(topics, root=tmp_path)
            msg = str(ctx.exception)
            self.assertIn("topics/demo-topic/index.html", msg)
            self.assertIn('figure[data-viz="cache-sim"]', msg)
            self.assertIn("missing <figcaption>", msg)

    def test_fails_when_figcaption_is_whitespace_and_label_is_empty(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            tmp_path = pathlib.Path(tmp)
            topics = self._create_temp_topic(
                tmp_path,
                "demo-topic",
                '<figure data-viz="empty-cap"><figcaption>   </figcaption></figure>',
                "OS.register('empty-cap', (host) => { OS.canvas(host, { height: 220, label: '   ', draw() {} }); });",
            )
            with self.assertRaises(ValueError) as ctx:
                build_hub.validate_canvas_accessibility(topics, root=tmp_path)
            msg = str(ctx.exception)
            self.assertIn("empty <figcaption>", msg)
            self.assertIn('figure[data-viz="empty-cap"]', msg)

    def test_passes_without_figcaption_when_explicit_label_provided(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            tmp_path = pathlib.Path(tmp)
            topics = self._create_temp_topic(
                tmp_path,
                "demo-topic",
                '<figure data-viz="labeled-sim"></figure>',
                "OS.register('labeled-sim', (host) => { OS.canvas(host, { height: 220, label: 'Pipeline stages', draw() {} }); });",
            )
            build_hub.validate_canvas_accessibility(topics, root=tmp_path)

    def test_passes_without_figcaption_when_decorative_true(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            tmp_path = pathlib.Path(tmp)
            topics = self._create_temp_topic(
                tmp_path,
                "demo-topic",
                '<figure data-viz="bg-mesh"></figure>',
                "OS.register('bg-mesh', (host) => { OS.canvas(host, { height: 180, decorative: true, draw() {} }); });",
            )
            build_hub.validate_canvas_accessibility(topics, root=tmp_path)

    def test_fails_when_decorative_false_and_no_figcaption(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            tmp_path = pathlib.Path(tmp)
            topics = self._create_temp_topic(
                tmp_path,
                "demo-topic",
                '<figure data-viz="non-dec"></figure>',
                "OS.register('non-dec', (host) => { OS.canvas(host, { height: 180, decorative: false, draw() {} }); });",
            )
            with self.assertRaises(ValueError):
                build_hub.validate_canvas_accessibility(topics, root=tmp_path)

    def test_passes_with_non_empty_figcaption_and_no_label(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            tmp_path = pathlib.Path(tmp)
            topics = self._create_temp_topic(
                tmp_path,
                "demo-topic",
                '<figure data-viz="captioned-sim"><figcaption><strong>MESI</strong> state transitions.</figcaption></figure>',
                "OS.register('captioned-sim', (host) => { OS.canvas(host, { height: 220, render() {} }); });",
            )
            build_hub.validate_canvas_accessibility(topics, root=tmp_path)


if __name__ == "__main__":
    unittest.main()
