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

    # --- Variables & static const bindings ---

    def test_fails_when_label_is_unknown_variable(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            tmp_path = pathlib.Path(tmp)
            topics = self._create_temp_topic(
                tmp_path,
                "demo-topic",
                '<figure data-viz="var-label"></figure>',
                "OS.register('var-label', (host) => { OS.canvas(host, { height: 220, label: dynamicLabel, draw() {} }); });",
            )
            with self.assertRaises(ValueError):
                build_hub.validate_canvas_accessibility(topics, root=tmp_path)

    def test_fails_when_label_is_mutable_let_variable(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            tmp_path = pathlib.Path(tmp)
            topics = self._create_temp_topic(
                tmp_path,
                "demo-topic",
                '<figure data-viz="let-label"></figure>',
                "OS.register('let-label', (host) => { let lbl = 'Pipeline'; lbl = ''; OS.canvas(host, { height: 220, label: lbl }); });",
            )
            with self.assertRaises(ValueError):
                build_hub.validate_canvas_accessibility(topics, root=tmp_path)

    def test_passes_when_label_and_opts_are_static_const(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            tmp_path = pathlib.Path(tmp)
            topics = self._create_temp_topic(
                tmp_path,
                "demo-topic",
                '<figure data-viz="const-label"></figure><figure data-viz="const-opts"></figure>',
                """
                const SHARED_LABEL = 'Cache hierarchy';
                OS.register('const-label', (host) => {
                  const label = SHARED_LABEL;
                  OS.canvas(host, { height: 220, label });
                });
                OS.register('const-opts', (host) => {
                  const opts = { height: 220, label: 'TLB lookup', draw() {} };
                  OS.canvas(host, opts);
                });
                """,
            )
            build_hub.validate_canvas_accessibility(topics, root=tmp_path)

    def test_fails_when_const_does_not_leak_across_sibling_registers(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            tmp_path = pathlib.Path(tmp)
            topics = self._create_temp_topic(
                tmp_path,
                "demo-topic",
                '<figure data-viz="viz-a"></figure><figure data-viz="viz-b"></figure>',
                """
                OS.register('viz-a', (host) => {
                  const LOCAL_LABEL = 'Only in A';
                  OS.canvas(host, { height: 220, label: LOCAL_LABEL });
                });
                OS.register('viz-b', (host) => {
                  OS.canvas(host, { height: 220, label: LOCAL_LABEL });
                });
                """,
            )
            with self.assertRaises(ValueError) as ctx:
                build_hub.validate_canvas_accessibility(topics, root=tmp_path)
            self.assertNotIn('figure[data-viz="viz-a"]', str(ctx.exception))
            self.assertIn('figure[data-viz="viz-b"]', str(ctx.exception))

    def test_fails_on_compound_decorative_and_duplicate_key_override(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            tmp_path = pathlib.Path(tmp)
            topics = self._create_temp_topic(
                tmp_path,
                "demo-topic",
                '<figure data-viz="compound-dec"></figure><figure data-viz="override-label"></figure><figure data-viz="ternary-label"></figure>',
                """
                OS.register('compound-dec', (host) => {
                  OS.canvas(host, { height: 200, decorative: true && false });
                });
                OS.register('override-label', (host) => {
                  OS.canvas(host, { height: 200, label: 'Valid', label: '' });
                });
                OS.register('ternary-label', (host) => {
                  OS.canvas(host, { height: 200, label: cond ? '' : 'a' + 'b' });
                });
                """,
            )
            with self.assertRaises(ValueError) as ctx:
                build_hub.validate_canvas_accessibility(topics, root=tmp_path)
            msg = str(ctx.exception)
            self.assertIn('figure[data-viz="compound-dec"]', msg)
            self.assertIn('figure[data-viz="override-label"]', msg)
            self.assertIn('figure[data-viz="ternary-label"]', msg)

    # --- Template strings & interpolation ---

    def test_fails_on_dynamic_only_template_interpolation(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            tmp_path = pathlib.Path(tmp)
            topics = self._create_temp_topic(
                tmp_path,
                "demo-topic",
                '<figure data-viz="dyn-tpl"></figure>',
                "OS.register('dyn-tpl', (host) => { OS.canvas(host, { height: 220, label: `  ${maybeEmpty}  ` }); });",
            )
            with self.assertRaises(ValueError):
                build_hub.validate_canvas_accessibility(topics, root=tmp_path)

    def test_passes_on_template_with_static_text_and_nested_templates(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            tmp_path = pathlib.Path(tmp)
            topics = self._create_temp_topic(
                tmp_path,
                "demo-topic",
                '<figure data-viz="tpl-sim"></figure>',
                """
                OS.register('tpl-sim', (host) => {
                  const note = `Outer ${fmt(`inner ${1}`)}`;
                  OS.canvas(host, { height: 220, label: `Cache ${level} state`, draw() { return note; } },);
                });
                """,
            )
            build_hub.validate_canvas_accessibility(topics, root=tmp_path)

    # --- Nested calls, comments, strings, and regexes ---

    def test_fails_when_label_only_appears_in_nested_call_or_helper_or_comment(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            tmp_path = pathlib.Path(tmp)
            topics = self._create_temp_topic(
                tmp_path,
                "demo-topic",
                '<figure data-viz="nested-cb"></figure><figure data-viz="helper-wrap"></figure><figure data-viz="comment-only"></figure>',
                """
                OS.register('nested-cb', (host) => {
                  const re = /['"{}]/g;
                  OS.canvas(host, {
                    height: 220,
                    draw() { helper({ label: 'not canvas label', re }); }
                  });
                });
                OS.register('helper-wrap', (host) => {
                  OS.canvas(host, makeOpts({ label: 'wrapped label' }));
                });
                OS.register('comment-only', (host) => {
                  // OS.canvas(host, { label: 'commented out' })
                  const doc = "OS.canvas(host, { label: 'in string' })";
                });
                """,
            )
            with self.assertRaises(ValueError) as ctx:
                build_hub.validate_canvas_accessibility(topics, root=tmp_path)
            msg = str(ctx.exception)
            self.assertIn('figure[data-viz="nested-cb"]', msg)
            self.assertIn('figure[data-viz="helper-wrap"]', msg)
            self.assertIn('figure[data-viz="comment-only"]', msg)

    def test_fails_when_one_of_multiple_canvas_calls_lacks_label(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            tmp_path = pathlib.Path(tmp)
            topics = self._create_temp_topic(
                tmp_path,
                "demo-topic",
                '<figure data-viz="multi-canvas"></figure>',
                """
                OS.register('multi-canvas', (host) => {
                  OS.canvas(host, { height: 150, label: 'First chart' });
                  OS.canvas(host, { height: 150, draw() {} });
                });
                """,
            )
            with self.assertRaises(ValueError):
                build_hub.validate_canvas_accessibility(topics, root=tmp_path)

    # --- Nested HTML figures, captions, and void elements ---

    def test_fails_when_only_nested_figure_has_figcaption(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            tmp_path = pathlib.Path(tmp)
            topics = self._create_temp_topic(
                tmp_path,
                "demo-topic",
                """
                <figure data-viz="outer-sim">
                  <div class="viz-host"></div>
                  <figure class="nested-ref">
                    <img src="ref.png" alt="Reference">
                    <figcaption>Inner figure caption only</figcaption>
                  </figure>
                </figure>
                """,
                "OS.register('outer-sim', (host) => { OS.canvas(host, { height: 220, render() {} }); });",
            )
            with self.assertRaises(ValueError) as ctx:
                build_hub.validate_canvas_accessibility(topics, root=tmp_path)
            self.assertIn('figure[data-viz="outer-sim"]', str(ctx.exception))

    def test_fails_when_figcaption_is_nested_inside_div(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            tmp_path = pathlib.Path(tmp)
            topics = self._create_temp_topic(
                tmp_path,
                "demo-topic",
                '<figure data-viz="wrapped-cap"><div><figcaption>Not a direct child</figcaption></div></figure>',
                "OS.register('wrapped-cap', (host) => { OS.canvas(host, { height: 220, render() {} }); });",
            )
            with self.assertRaises(ValueError) as ctx:
                build_hub.validate_canvas_accessibility(topics, root=tmp_path)
            self.assertIn('figure[data-viz="wrapped-cap"]', str(ctx.exception))

    def test_fails_when_uncaptioned_figure_contains_void_elements_or_is_unclosed(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            tmp_path = pathlib.Path(tmp)
            topics = self._create_temp_topic(
                tmp_path,
                "demo-topic",
                '<figure data-viz="with-void"><input type="range" min="0" max="10"><img src="a.png" alt="a"><br></figure>'
                '<figure data-viz="unclosed-fig"><div class="host"></div>',
                """
                OS.register('with-void', (host) => { OS.canvas(host, { height: 220 }); });
                OS.register('unclosed-fig', (host) => { OS.canvas(host, { height: 220 }); });
                """,
            )
            with self.assertRaises(ValueError) as ctx:
                build_hub.validate_canvas_accessibility(topics, root=tmp_path)
            msg = str(ctx.exception)
            self.assertIn('figure[data-viz="with-void"]', msg)
            self.assertIn('figure[data-viz="unclosed-fig"]', msg)


if __name__ == "__main__":
    unittest.main()
