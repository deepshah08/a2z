#!/usr/bin/env python3
"""Generate unified A2Z Hub index.html and inject shared switcher navbars into all topics."""

from __future__ import annotations

import html
from html.parser import HTMLParser
import json
import pathlib
import re
from typing import NamedTuple

ROOT = pathlib.Path(__file__).resolve().parent.parent
MANIFEST_PATH = ROOT / "topics.json"

NAV_START = "<!-- A2Z-HUB-NAV:START -->"
NAV_END = "<!-- A2Z-HUB-NAV:END -->"
CSS_MARKER = "<!-- A2Z-HUB-CSS -->"

PLACEHOLDER_EXAMPLES = ["Raft", "TLB", "ZGC", "Reed-Solomon", "Dickey-Fuller"]
EMPTY_STATE_SUGGESTIONS = ["Dickey-Fuller", "Raft", "TLB", "Bloom"]


def _clean_chapter_title(raw: str) -> str:
    """Normalize whitespace and clean simple inline LaTeX delimiters for plain-text display."""
    text = " ".join(raw.split())
    if "$" in text:
        text = re.sub(r"\$([^$]+)\$", r"\1", text)
        text = text.replace(r"\times", "×").replace(r"\cdot", "·")
        text = re.sub(r"\^\{([^}]+)\}", r"^\1", text)
    return " ".join(text.split())


class _ChapterHTMLParser(HTMLParser):
    """Stdlib HTML parser extracting chapter anchor IDs, numbers, titles, tags, and TOC labels."""

    def __init__(self, require_chapter_class: bool = True) -> None:
        super().__init__(convert_charrefs=True)
        self.require_chapter_class = require_chapter_class
        self.chapters: list[dict[str, str]] = []
        self.toc_labels: dict[str, str] = {}
        self._depth = 0
        self._in_chapter = False
        self._chapter_depth = 0
        self._cur: dict[str, str] | None = None
        self._capture_field: str | None = None
        self._capture_depth = 0
        self._capture_buf: list[str] = []
        self._toc_href: str | None = None
        self._toc_depth = 0
        self._toc_buf: list[str] = []

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        self._depth += 1
        attr_map = dict(attrs)
        cls_tokens = (attr_map.get("class") or "").split()
        el_id = (attr_map.get("id") or "").strip()

        if tag == "a" and not self._in_chapter:
            href = (attr_map.get("href") or "").strip()
            if href.startswith("#") and len(href) > 1:
                self._toc_href = href[1:]
                self._toc_depth = self._depth
                self._toc_buf = []

        if not self._in_chapter and tag in ("section", "article") and el_id:
            if not self.require_chapter_class or "chapter" in cls_tokens:
                self._in_chapter = True
                self._chapter_depth = self._depth
                self._cur = {"id": el_id, "num": "", "tag": "", "title": ""}
                return

        if self._in_chapter and self._cur is not None and self._capture_field is None:
            if not self._cur["title"] and tag in ("h2", "h3"):
                self._capture_field = "title"
                self._capture_depth = self._depth
                self._capture_buf = []
            elif not self._cur["num"] and "ch-num" in cls_tokens:
                self._capture_field = "num"
                self._capture_depth = self._depth
                self._capture_buf = []
            elif not self._cur["tag"] and "ch-tag" in cls_tokens:
                self._capture_field = "tag"
                self._capture_depth = self._depth
                self._capture_buf = []

    def handle_data(self, data: str) -> None:
        if self._capture_field is not None:
            self._capture_buf.append(data)
        if self._toc_href is not None:
            self._toc_buf.append(data)

    def handle_endtag(self, tag: str) -> None:
        if self._toc_href is not None:
            if self._depth == self._toc_depth and tag == "a":
                label = " ".join("".join(self._toc_buf).split())
                if label and self._toc_href not in self.toc_labels:
                    self.toc_labels[self._toc_href] = label
                self._toc_href = None
                self._toc_buf = []
            elif tag == "span":
                self._toc_buf.append(" ")

        if self._capture_field is not None and self._depth == self._capture_depth:
            val = " ".join("".join(self._capture_buf).split())
            if self._cur is not None:
                self._cur[self._capture_field] = val
            self._capture_field = None
            self._capture_buf = []

        if self._in_chapter and self._depth == self._chapter_depth and tag in ("section", "article"):
            if self._cur is not None and self._cur["title"]:
                self.chapters.append(self._cur)
            self._in_chapter = False
            self._cur = None

        self._depth = max(0, self._depth - 1)


def extract_topic_chapters(topic_html: str) -> list[list[str]]:
    """Extract compact chapter tuples [id, num, title] or [id, num, title, extra] from a topic guide."""
    parser = _ChapterHTMLParser(require_chapter_class=True)
    parser.feed(topic_html)
    raw_chapters = parser.chapters
    toc_labels = parser.toc_labels

    if not raw_chapters:
        fallback = _ChapterHTMLParser(require_chapter_class=False)
        fallback.feed(topic_html)
        raw_chapters = fallback.chapters
        if not toc_labels:
            toc_labels = fallback.toc_labels

    result: list[list[str]] = []
    for idx, ch in enumerate(raw_chapters, start=1):
        ch_id = ch["id"]
        raw_num = ch["num"].strip()
        num = raw_num.lstrip("0") or raw_num if raw_num.isdigit() else (raw_num or str(idx))
        title = _clean_chapter_title(ch["title"])
        title_lower = title.lower()

        seen_extra: set[str] = set()
        extra_tokens: list[str] = []
        for candidate in (ch["tag"], toc_labels.get(ch_id, "")):
            cleaned = _clean_chapter_title(candidate)
            if not cleaned:
                continue
            # Strip leading chapter number prefix from TOC labels (e.g. "12 WAL & ...")
            cleaned = re.sub(r"^\d+\s+", "", cleaned).strip()
            for token in re.findall(r"[A-Za-z0-9][A-Za-z0-9._/+-]*", cleaned):
                tl = token.lower()
                if len(tl) < 2 or tl in title_lower or tl in seen_extra:
                    continue
                seen_extra.add(tl)
                extra_tokens.append(token)

        entry = [ch_id, num, title]
        if extra_tokens:
            entry.append(" ".join(extra_tokens))
        result.append(entry)

    return result


def validate_search_examples(
    examples: list[str],
    card_search_blobs: dict[str, str],
    label: str = "search placeholder",
) -> None:
    """Fail the build if any advertised search example matches zero topic cards."""
    missing = [
        ex for ex in examples
        if not any(ex.lower() in blob for blob in card_search_blobs.values())
    ]
    if missing:
        raise ValueError(
            f"Build check failed: {label} example(s) matched 0 topic cards: {', '.join(missing)}"
        )


_HTML_VOID_ELEMENTS = frozenset({
    "area", "base", "br", "col", "embed", "hr", "img", "input",
    "link", "meta", "param", "source", "track", "wbr",
})


class _VizFigureParser(HTMLParser):
    """Extract all figure[data-viz] elements and their direct figcaption text."""

    def __init__(self) -> None:
        super().__init__(convert_charrefs=True)
        self.figures: list[dict[str, str | bool]] = []
        self._tag_stack: list[str] = []
        self._fig_stack: list[dict[str, object]] = []

    def _emit_figure(self, fig: dict[str, object]) -> None:
        viz = fig["viz"]
        if viz is None:
            return
        cap_buf = fig["cap_buf"]
        cap_text = " ".join("".join(cap_buf).split()) if isinstance(cap_buf, list) else ""
        self.figures.append({
            "viz": str(viz),
            "has_figcaption": bool(fig["has_cap"]),
            "caption_text": cap_text,
        })

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        tag_l = tag.lower()
        if tag_l in _HTML_VOID_ELEMENTS:
            if tag_l == "br" and self._fig_stack and self._fig_stack[-1]["in_cap"]:
                cap_buf = self._fig_stack[-1]["cap_buf"]
                if isinstance(cap_buf, list):
                    cap_buf.append(" ")
            return
        parent_tag = self._tag_stack[-1] if self._tag_stack else None
        self._tag_stack.append(tag_l)
        attr_map = {k.lower(): (v if v is not None else "") for k, v in attrs}
        if tag_l == "figure":
            self._fig_stack.append({
                "viz": attr_map["data-viz"].strip() if "data-viz" in attr_map else None,
                "in_cap": False,
                "cap_buf": [],
                "has_cap": False,
            })
        elif tag_l == "figcaption" and self._fig_stack and parent_tag == "figure":
            top = self._fig_stack[-1]
            if not top["has_cap"]:
                top["in_cap"] = True
                top["has_cap"] = True

    def handle_startendtag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        tag_l = tag.lower()
        if tag_l == "br" and self._fig_stack and self._fig_stack[-1]["in_cap"]:
            cap_buf = self._fig_stack[-1]["cap_buf"]
            if isinstance(cap_buf, list):
                cap_buf.append(" ")
            return
        if tag_l == "figure":
            attr_map = {k.lower(): (v if v is not None else "") for k, v in attrs}
            if "data-viz" in attr_map:
                self.figures.append({
                    "viz": attr_map["data-viz"].strip(),
                    "has_figcaption": False,
                    "caption_text": "",
                })

    def handle_data(self, data: str) -> None:
        if self._fig_stack:
            top = self._fig_stack[-1]
            if top["in_cap"]:
                cap_buf = top["cap_buf"]
                if isinstance(cap_buf, list):
                    cap_buf.append(data)

    def handle_endtag(self, tag: str) -> None:
        tag_l = tag.lower()
        if tag_l in _HTML_VOID_ELEMENTS:
            return
        if tag_l == "figcaption" and self._fig_stack and self._fig_stack[-1]["in_cap"]:
            self._fig_stack[-1]["in_cap"] = False
        elif tag_l == "figure" and self._fig_stack:
            self._emit_figure(self._fig_stack.pop())
        if tag_l in self._tag_stack:
            while self._tag_stack and self._tag_stack.pop() != tag_l:
                pass

    def close(self) -> None:
        super().close()
        while self._fig_stack:
            self._emit_figure(self._fig_stack.pop())


class _JsToken(NamedTuple):
    kind: str
    value: str


_JS_REGEX_PREV_KEYWORDS = frozenset({
    "return", "case", "throw", "in", "of", "typeof", "void", "delete",
    "instanceof", "new", "yield", "await", "else", "do",
})
_JS_REGEX_NON_PREV_PUNCTS = frozenset({")", "]", "++", "--"})
_JS_MULTI_PUNCTS = (
    "...", "===", "!==", ">>>", "&&=", "||=", "??=", "**=", "<<=", ">>=",
    "=>", "?.", "&&", "||", "??", "++", "--", "==", "!=", "<=", ">=",
    "+=", "-=", "*=", "/=", "%=", "**", "<<", ">>",
)
_JS_SIMPLE_ESCAPES = {
    "n": "\n", "r": "\r", "t": "\t", "b": "\b", "f": "\f", "v": "\v", "0": "\0",
}


def _decode_js_escape(src: str, pos: int) -> tuple[str, int]:
    """Decode a JS escape starting after the backslash at pos."""
    n = len(src)
    if pos >= n:
        return "", n
    ch = src[pos]
    if ch == "\r":
        return "", pos + 2 if (pos + 1 < n and src[pos + 1] == "\n") else pos + 1
    if ch == "\n":
        return "", pos + 1
    if ch in _JS_SIMPLE_ESCAPES:
        return _JS_SIMPLE_ESCAPES[ch], pos + 1
    if ch == "x" and pos + 2 < n:
        hex_part = src[pos + 1:pos + 3]
        try:
            return chr(int(hex_part, 16)), pos + 3
        except ValueError:
            return ch, pos + 1
    if ch == "u":
        if pos + 1 < n and src[pos + 1] == "{":
            end = src.find("}", pos + 2)
            if end != -1:
                try:
                    return chr(int(src[pos + 2:end], 16)), end + 1
                except ValueError:
                    pass
        elif pos + 4 < n:
            hex_part = src[pos + 1:pos + 5]
            try:
                return chr(int(hex_part, 16)), pos + 5
            except ValueError:
                pass
    return ch, pos + 1


def _scan_js_template_segment(src: str, pos: int) -> tuple[str, str, int]:
    """Scan template text starting at pos until unescaped '`' or '${'."""
    n = len(src)
    out: list[str] = []
    while pos < n:
        ch = src[pos]
        if ch == "\\":
            decoded, pos = _decode_js_escape(src, pos + 1)
            out.append(decoded)
            continue
        if ch == "`":
            return "END", "".join(out), pos + 1
        if ch == "$" and pos + 1 < n and src[pos + 1] == "{":
            return "EXPR", "".join(out), pos + 2
        out.append(ch)
        pos += 1
    return "END", "".join(out), n


def _tokenize_js(src: str) -> list[_JsToken]:
    """Tokenize JavaScript source into typed tokens, skipping whitespace and comments."""
    tokens: list[_JsToken] = []
    n = len(src)
    pos = 0
    template_brace_stack: list[int] = []

    while pos < n:
        ch = src[pos]
        if ch.isspace():
            pos += 1
            continue
        if src.startswith("//", pos):
            nl = src.find("\n", pos + 2)
            pos = n if nl == -1 else nl + 1
            continue
        if src.startswith("/*", pos):
            end = src.find("*/", pos + 2)
            pos = n if end == -1 else end + 2
            continue
        if ch in ("'", '"'):
            quote = ch
            pos += 1
            buf: list[str] = []
            while pos < n:
                c = src[pos]
                if c == "\\":
                    decoded, pos = _decode_js_escape(src, pos + 1)
                    buf.append(decoded)
                    continue
                if c == quote:
                    pos += 1
                    break
                buf.append(c)
                pos += 1
            tokens.append(_JsToken("STRING", "".join(buf)))
            continue
        if ch == "`":
            term, text, pos = _scan_js_template_segment(src, pos + 1)
            if term == "END":
                tokens.append(_JsToken("TEMPLATE_SIMPLE", text))
            else:
                tokens.append(_JsToken("TEMPLATE_HEAD", text))
                template_brace_stack.append(0)
            continue
        if ch == "{":
            if template_brace_stack:
                template_brace_stack[-1] += 1
            tokens.append(_JsToken("PUNCT", "{"))
            pos += 1
            continue
        if ch == "}":
            if template_brace_stack and template_brace_stack[-1] == 0:
                template_brace_stack.pop()
                term, text, pos = _scan_js_template_segment(src, pos + 1)
                if term == "END":
                    tokens.append(_JsToken("TEMPLATE_TAIL", text))
                else:
                    tokens.append(_JsToken("TEMPLATE_MIDDLE", text))
                    template_brace_stack.append(0)
                continue
            if template_brace_stack:
                template_brace_stack[-1] -= 1
            tokens.append(_JsToken("PUNCT", "}"))
            pos += 1
            continue
        if ch == "/":
            prev = tokens[-1] if tokens else None
            can_regex = (
                prev is None
                or (prev.kind == "PUNCT" and prev.value not in _JS_REGEX_NON_PREV_PUNCTS)
                or (prev.kind == "IDENT" and prev.value in _JS_REGEX_PREV_KEYWORDS)
                or prev.kind in ("TEMPLATE_HEAD", "TEMPLATE_MIDDLE")
            )
            if can_regex:
                start = pos
                pos += 1
                in_class = False
                while pos < n:
                    c = src[pos]
                    if c == "\\" and pos + 1 < n:
                        pos += 2
                        continue
                    if c == "[":
                        in_class = True
                    elif c == "]":
                        in_class = False
                    elif c == "/" and not in_class:
                        pos += 1
                        while pos < n and src[pos].isalpha():
                            pos += 1
                        break
                    elif c in ("\n", "\r"):
                        break
                    pos += 1
                tokens.append(_JsToken("REGEX", src[start:pos]))
                continue
        if ch.isalpha() or ch in ("_", "$"):
            start = pos
            pos += 1
            while pos < n and (src[pos].isalnum() or src[pos] in ("_", "$")):
                pos += 1
            tokens.append(_JsToken("IDENT", src[start:pos]))
            continue
        if ch.isdigit() or (ch == "." and pos + 1 < n and src[pos + 1].isdigit()):
            start = pos
            pos += 1
            while pos < n and (src[pos].isalnum() or src[pos] in (".", "_")):
                pos += 1
            tokens.append(_JsToken("NUMBER", src[start:pos]))
            continue
        matched_punct = ""
        for p in _JS_MULTI_PUNCTS:
            if src.startswith(p, pos):
                matched_punct = p
                break
        if matched_punct:
            tokens.append(_JsToken("PUNCT", matched_punct))
            pos += len(matched_punct)
        else:
            tokens.append(_JsToken("PUNCT", ch))
            pos += 1
    return tokens


def _find_matching_delim(
    tokens: list[_JsToken],
    start_idx: int,
    open_val: str,
    close_val: str,
) -> int:
    """Return index of matching close delimiter for tokens[start_idx], or -1."""
    depth = 0
    for i in range(start_idx, len(tokens)):
        tok = tokens[i]
        if tok.kind == "PUNCT":
            if tok.value == open_val:
                depth += 1
            elif tok.value == close_val:
                depth -= 1
                if depth == 0:
                    return i
    return -1


def _find_template_tail(tokens: list[_JsToken], head_idx: int) -> int:
    """Return index of matching TEMPLATE_TAIL for tokens[head_idx] == TEMPLATE_HEAD, or -1."""
    depth = 0
    for i in range(head_idx, len(tokens)):
        kind = tokens[i].kind
        if kind == "TEMPLATE_HEAD":
            depth += 1
        elif kind == "TEMPLATE_TAIL":
            depth -= 1
            if depth == 0:
                return i
    return -1


def _split_top_level(tokens: list[_JsToken], sep_val: str) -> list[list[_JsToken]]:
    """Split token slice on PUNCT(sep_val) at top-level nesting depth."""
    parts: list[list[_JsToken]] = []
    cur: list[_JsToken] = []
    depth_p = depth_b = depth_k = depth_t = 0
    for tok in tokens:
        if tok.kind == "TEMPLATE_HEAD":
            depth_t += 1
        elif tok.kind == "TEMPLATE_TAIL":
            depth_t = max(0, depth_t - 1)
        elif tok.kind == "PUNCT":
            v = tok.value
            if v == "(":
                depth_p += 1
            elif v == ")":
                depth_p = max(0, depth_p - 1)
            elif v == "{":
                depth_b += 1
            elif v == "}":
                depth_b = max(0, depth_b - 1)
            elif v == "[":
                depth_k += 1
            elif v == "]":
                depth_k = max(0, depth_k - 1)
            elif v == sep_val and depth_p == 0 and depth_b == 0 and depth_k == 0 and depth_t == 0:
                parts.append(cur)
                cur = []
                continue
        cur.append(tok)
    parts.append(cur)
    return parts


def _extract_call_args(
    tokens: list[_JsToken],
    open_paren_idx: int,
) -> tuple[list[list[_JsToken]], int]:
    """Extract top-level argument token slices from a call starting at '('."""
    close_idx = _find_matching_delim(tokens, open_paren_idx, "(", ")")
    if close_idx == -1:
        return [], len(tokens) - 1
    inner = tokens[open_paren_idx + 1:close_idx]
    if not inner:
        return [], close_idx
    args = _split_top_level(inner, ",")
    if args and not args[-1]:
        args.pop()
    return args, close_idx


def _scan_simple_expr(tokens: list[_JsToken], start_idx: int) -> tuple[list[_JsToken], int]:
    """Scan a JS initializer expression starting at start_idx, handling ASI."""
    n = len(tokens)
    pos = start_idx
    out: list[_JsToken] = []

    def _consume_atom(idx: int) -> int:
        if idx >= n:
            return idx
        tok = tokens[idx]
        if tok.kind in ("STRING", "TEMPLATE_SIMPLE", "NUMBER", "IDENT", "REGEX"):
            out.append(tok)
            return idx + 1
        if tok.kind == "TEMPLATE_HEAD":
            tail = _find_template_tail(tokens, idx)
            end = n if tail == -1 else tail + 1
            out.extend(tokens[idx:end])
            return end
        if tok.kind == "PUNCT" and tok.value in ("{", "(", "["):
            close_ch = {"{": "}", "(": ")", "[": "]"}[tok.value]
            end_delim = _find_matching_delim(tokens, idx, tok.value, close_ch)
            end = n if end_delim == -1 else end_delim + 1
            out.extend(tokens[idx:end])
            return end
        return idx

    pos = _consume_atom(pos)
    while pos < n and tokens[pos].kind == "PUNCT" and tokens[pos].value == "+":
        out.append(tokens[pos])
        next_pos = _consume_atom(pos + 1)
        if next_pos == pos + 1:
            break
        pos = next_pos
    return out, pos


def _collect_const_bindings(
    tokens: list[_JsToken],
    *,
    skip_os_register: bool = False,
) -> dict[str, list[_JsToken] | None]:
    """Collect statically bound `const name = expr` declarations from a token slice."""
    bindings: dict[str, list[_JsToken] | None] = {}
    n = len(tokens)
    i = 0
    while i < n:
        if skip_os_register and _is_os_member_call(tokens, i, "register"):
            close_idx = _find_matching_delim(tokens, i + 3, "(", ")")
            i = n if close_idx == -1 else close_idx + 1
            continue
        tok = tokens[i]
        if tok.kind == "IDENT" and tok.value == "const":
            j = i + 1
            while j + 2 < n and tokens[j].kind == "IDENT" and tokens[j + 1] == _JsToken("PUNCT", "="):
                name = tokens[j].value
                expr, next_j = _scan_simple_expr(tokens, j + 2)
                # Ensure the initializer wasn't followed by a binary operator (e.g. `true && false`)
                if next_j < n and tokens[next_j].kind == "PUNCT" and tokens[next_j].value in (
                    "&&", "||", "??", "?", "==", "===", "!=", "!==", "<", ">", "<=", ">=",
                    "-", "*", "/", "%", ".", "?.", "(", "[",
                ):
                    bindings[name] = None
                    break
                if name in bindings:
                    bindings[name] = None
                else:
                    bindings[name] = expr if expr else None
                if next_j < n and tokens[next_j] == _JsToken("PUNCT", ","):
                    j = next_j + 1
                    continue
                j = next_j
                break
            i = max(i + 1, j)
            continue
        i += 1
    return bindings


def _unwrap_parens(tokens: list[_JsToken]) -> list[_JsToken]:
    while (
        len(tokens) >= 2
        and tokens[0] == _JsToken("PUNCT", "(")
        and _find_matching_delim(tokens, 0, "(", ")") == len(tokens) - 1
    ):
        tokens = tokens[1:-1]
    return tokens


def _eval_static_true(
    tokens: list[_JsToken],
    env: dict[str, list[_JsToken] | None],
    seen: frozenset[str] = frozenset(),
) -> bool:
    """Return True iff tokens statically evaluate to boolean literal `true`."""
    tokens = _unwrap_parens(tokens)
    if len(tokens) != 1 or tokens[0].kind != "IDENT":
        return False
    name = tokens[0].value
    if name == "true":
        return True
    if name in env and name not in seen and env[name] is not None:
        return _eval_static_true(env[name], env, seen | {name})
    return False


def _eval_static_string_literal(
    tokens: list[_JsToken],
    env: dict[str, list[_JsToken] | None],
    seen: frozenset[str] = frozenset(),
) -> str | None:
    """Return exact string value if tokens statically evaluate to a plain string, else None."""
    tokens = _unwrap_parens(tokens)
    if len(tokens) == 1:
        tok = tokens[0]
        if tok.kind in ("STRING", "TEMPLATE_SIMPLE"):
            return tok.value
        if tok.kind == "IDENT" and tok.value in env and tok.value not in seen and env[tok.value] is not None:
            return _eval_static_string_literal(env[tok.value], env, seen | {tok.value})
    return None


_JS_LOWER_THAN_PLUS_OPS = frozenset({
    "?", ":", "&&", "||", "??", ",", "=", "+=", "-=", "*=", "/=", "%=",
    "&&=", "||=", "??=", "==", "===", "!=", "!==", "<", ">", "<=", ">=",
})


def _has_top_level_punct(tokens: list[_JsToken], puncts: frozenset[str]) -> bool:
    depth_p = depth_b = depth_k = depth_t = 0
    for tok in tokens:
        if tok.kind == "TEMPLATE_HEAD":
            depth_t += 1
        elif tok.kind == "TEMPLATE_TAIL":
            depth_t = max(0, depth_t - 1)
        elif tok.kind == "PUNCT":
            v = tok.value
            if v == "(":
                depth_p += 1
            elif v == ")":
                depth_p = max(0, depth_p - 1)
            elif v == "{":
                depth_b += 1
            elif v == "}":
                depth_b = max(0, depth_b - 1)
            elif v == "[":
                depth_k += 1
            elif v == "]":
                depth_k = max(0, depth_k - 1)
            elif v in puncts and depth_p == 0 and depth_b == 0 and depth_k == 0 and depth_t == 0:
                return True
    return False


def _eval_static_nonempty_string(
    tokens: list[_JsToken],
    env: dict[str, list[_JsToken] | None],
    seen: frozenset[str] = frozenset(),
) -> bool:
    """Return True iff tokens statically guarantee a non-empty (non-whitespace) string."""
    tokens = _unwrap_parens(tokens)
    if not tokens:
        return False

    # Handle top-level string concatenation `a + b + ...` (only when no lower-precedence op is present)
    if not _has_top_level_punct(tokens, _JS_LOWER_THAN_PLUS_OPS):
        plus_parts = _split_top_level(tokens, "+")
        if len(plus_parts) > 1:
            if any(not part for part in plus_parts):
                return False
            return any(_eval_static_nonempty_string(part, env, seen) for part in plus_parts)

    if len(tokens) == 1:
        tok = tokens[0]
        if tok.kind in ("STRING", "TEMPLATE_SIMPLE"):
            return bool(tok.value.strip())
        if tok.kind == "IDENT":
            name = tok.value
            if name in env and name not in seen and env[name] is not None:
                return _eval_static_nonempty_string(env[name], env, seen | {name})
            return False
        return False

    # Handle template literal with `${...}` interpolation
    if tokens[0].kind == "TEMPLATE_HEAD" and _find_template_tail(tokens, 0) == len(tokens) - 1:
        depth = 0
        expr_start = 1
        for i, tok in enumerate(tokens):
            if tok.kind == "TEMPLATE_HEAD":
                if depth == 0:
                    if tok.value.strip():
                        return True
                    expr_start = i + 1
                depth += 1
            elif tok.kind == "TEMPLATE_MIDDLE" and depth == 1:
                if _eval_static_nonempty_string(tokens[expr_start:i], env, seen):
                    return True
                if tok.value.strip():
                    return True
                expr_start = i + 1
            elif tok.kind == "TEMPLATE_TAIL":
                depth -= 1
                if depth == 0:
                    if _eval_static_nonempty_string(tokens[expr_start:i], env, seen):
                        return True
                    if tok.value.strip():
                        return True
        return False

    return False


def _parse_object_literal_props(
    tokens: list[_JsToken],
    env: dict[str, list[_JsToken] | None],
    seen: frozenset[str] = frozenset(),
) -> dict[str, list[_JsToken] | None] | None:
    """Parse top-level properties of a JS object literal (last key wins)."""
    tokens = _unwrap_parens(tokens)
    if (
        len(tokens) < 2
        or tokens[0] != _JsToken("PUNCT", "{")
        or _find_matching_delim(tokens, 0, "{", "}") != len(tokens) - 1
    ):
        return None
    inner = tokens[1:-1]
    props: dict[str, list[_JsToken] | None] = {}
    for entry in _split_top_level(inner, ","):
        if not entry:
            continue
        # Handle spread `...obj`
        if entry[0] == _JsToken("PUNCT", "..."):
            spread_expr = entry[1:]
            spread_props: dict[str, list[_JsToken] | None] | None = None
            if len(spread_expr) == 1 and spread_expr[0].kind == "IDENT":
                sname = spread_expr[0].value
                if sname in env and sname not in seen and env[sname] is not None:
                    spread_props = _parse_object_literal_props(env[sname], env, seen | {sname})
            else:
                spread_props = _parse_object_literal_props(spread_expr, env, seen)
            if spread_props:
                props.update(spread_props)
            continue

        # Handle shorthand `{ label }`
        if len(entry) == 1 and entry[0].kind == "IDENT":
            props[entry[0].value] = [entry[0]]
            continue

        # Handle getter/setter/method shorthand (not statically a label/decorative literal)
        if (
            len(entry) >= 3
            and entry[0].kind == "IDENT"
            and entry[0].value in ("get", "set")
            and entry[1].kind == "IDENT"
            and entry[2] == _JsToken("PUNCT", "(")
        ):
            props[entry[1].value] = None
            continue
        if len(entry) >= 2 and entry[0].kind in ("IDENT", "STRING") and entry[1] == _JsToken("PUNCT", "("):
            props[entry[0].value] = None
            continue

        # Standard `key: value` or `['key']: value`
        key_name: str | None = None
        colon_idx = -1
        if len(entry) >= 3 and entry[0].kind in ("IDENT", "STRING") and entry[1] == _JsToken("PUNCT", ":"):
            key_name = entry[0].value
            colon_idx = 1
        elif (
            len(entry) >= 5
            and entry[0] == _JsToken("PUNCT", "[")
            and entry[2] == _JsToken("PUNCT", "]")
            and entry[3] == _JsToken("PUNCT", ":")
            and entry[1].kind in ("STRING", "TEMPLATE_SIMPLE")
        ):
            key_name = entry[1].value
            colon_idx = 3

        if key_name is not None and colon_idx != -1:
            props[key_name] = entry[colon_idx + 1:]

    return props


def _canvas_opts_has_explicit_a11y(
    opts_tokens: list[_JsToken],
    env: dict[str, list[_JsToken] | None],
    seen: frozenset[str] = frozenset(),
) -> bool:
    """Return True iff OS.canvas opts statically sets non-empty label or decorative: true."""
    opts_tokens = _unwrap_parens(opts_tokens)
    if not opts_tokens:
        return False
    if len(opts_tokens) == 1 and opts_tokens[0].kind == "IDENT":
        name = opts_tokens[0].value
        if name in env and name not in seen and env[name] is not None:
            return _canvas_opts_has_explicit_a11y(env[name], env, seen | {name})
        return False

    props = _parse_object_literal_props(opts_tokens, env, seen)
    if props is None:
        return False

    dec_tokens = props.get("decorative")
    if dec_tokens is not None and _eval_static_true(dec_tokens, env):
        return True

    label_tokens = props.get("label")
    if label_tokens is not None and _eval_static_nonempty_string(label_tokens, env):
        return True

    return False


def _is_os_member_call(tokens: list[_JsToken], idx: int, member: str) -> bool:
    """Check if tokens[idx:] starts an `OS.<member>(` (or `window.OS.<member>(`) call."""
    if idx + 3 >= len(tokens):
        return False
    if not (
        tokens[idx] == _JsToken("IDENT", "OS")
        and tokens[idx + 1] == _JsToken("PUNCT", ".")
        and tokens[idx + 2] == _JsToken("IDENT", member)
        and tokens[idx + 3] == _JsToken("PUNCT", "(")
    ):
        return False
    if idx >= 1 and tokens[idx - 1] == _JsToken("PUNCT", "."):
        return idx >= 2 and tokens[idx - 2] == _JsToken("IDENT", "window")
    return True


def _extract_js_register_calls(
    js_source: str,
) -> dict[str, list[tuple[list[_JsToken], dict[str, list[_JsToken] | None]]]]:
    """Map visualizer name -> list of (register_body_tokens, const_env) tuples."""
    tokens = _tokenize_js(js_source)
    file_env = _collect_const_bindings(tokens, skip_os_register=True)
    calls: dict[str, list[tuple[list[_JsToken], dict[str, list[_JsToken] | None]]]] = {}

    for i in range(len(tokens)):
        if _is_os_member_call(tokens, i, "register"):
            args, close_idx = _extract_call_args(tokens, i + 3)
            if not args:
                continue
            viz_name = _eval_static_string_literal(args[0], file_env)
            if viz_name is None:
                continue
            body_tokens = tokens[i + 4:close_idx]
            local_env = dict(file_env)
            local_env.update(_collect_const_bindings(body_tokens))
            calls.setdefault(viz_name, []).append((body_tokens, local_env))
    return calls


def _extract_canvas_second_args(register_tokens: list[_JsToken]) -> list[list[_JsToken]]:
    """Extract the second-argument token slice for each OS.canvas(host, opts) call."""
    args_list: list[list[_JsToken]] = []
    for i in range(len(register_tokens)):
        if _is_os_member_call(register_tokens, i, "canvas"):
            call_args, _ = _extract_call_args(register_tokens, i + 3)
            if len(call_args) >= 2:
                args_list.append(call_args[1])
            else:
                args_list.append([])
    return args_list


def validate_canvas_accessibility(
    topics: list[dict],
    root: pathlib.Path = ROOT,
) -> None:
    """Verify every figure[data-viz] has a non-empty <figcaption> or explicit OS.canvas label/decorative."""
    errors: list[str] = []

    for topic in topics:
        slug = topic["slug"]
        idx_path = root / "topics" / slug / "index.html"
        rel_html = idx_path.relative_to(root)
        topic_html = idx_path.read_text(encoding="utf-8")

        parser = _VizFigureParser()
        parser.feed(topic_html)
        parser.close()

        uncaptioned = [fig for fig in parser.figures if not fig["caption_text"]]
        if not uncaptioned:
            continue

        # Load JS visualizer files for this topic only when needed
        assets_dir = root / "topics" / slug / "assets"
        js_files: list[pathlib.Path] = []
        seen_paths: set[pathlib.Path] = set()
        for name in topic.get("vizFiles", []):
            p = assets_dir / name
            if p.exists() and p not in seen_paths:
                js_files.append(p)
                seen_paths.add(p)
        if assets_dir.exists():
            for p in sorted(assets_dir.glob("viz-*.js")):
                if p not in seen_paths:
                    js_files.append(p)
                    seen_paths.add(p)

        reg_calls: dict[str, list[tuple[list[_JsToken], dict[str, list[_JsToken] | None]]]] = {}
        for jf in js_files:
            js_text = jf.read_text(encoding="utf-8")
            for viz_name, blocks in _extract_js_register_calls(js_text).items():
                reg_calls.setdefault(viz_name, []).extend(blocks)

        for fig in uncaptioned:
            viz_name = str(fig["viz"])
            blocks = reg_calls.get(viz_name, [])
            canvas_checks: list[bool] = []
            for body_tokens, const_env in blocks:
                for opts_tokens in _extract_canvas_second_args(body_tokens):
                    canvas_checks.append(_canvas_opts_has_explicit_a11y(opts_tokens, const_env))

            has_explicit = bool(canvas_checks) and all(canvas_checks)
            if not has_explicit:
                cap_reason = "empty <figcaption>" if fig["has_figcaption"] else "missing <figcaption>"
                errors.append(
                    f"{rel_html}: figure[data-viz=\"{viz_name}\"] has {cap_reason} "
                    f"and no corresponding OS.canvas(...) call with non-empty opts.label or opts.decorative: true"
                )

    if errors:
        detail = "\n  - ".join(errors)
        raise ValueError(
            f"Build check failed: canvas accessibility violations detected ({len(errors)}):\n  - {detail}"
        )


def render_nav(topics: list[dict], active_slug: str | None, root_prefix: str) -> str:
    """Build the unified top switcher navbar HTML."""
    brand_cls = "a2z-hub-brand"
    brand_href = f"{root_prefix}index.html"
    links = []
    for t in topics:
        slug = t["slug"]
        cls = "a2z-hub-link is-active" if slug == active_slug else "a2z-hub-link"
        aria = ' aria-current="page"' if slug == active_slug else ""
        href = f"{root_prefix}topics/{slug}/index.html"
        label = html.escape(t["shortTitle"])
        links.append(f'      <a class="{cls}" href="{href}"{aria}>{label}</a>')

    links_html = "\n".join(links)
    return (
        f"{NAV_START}\n"
        f'<nav class="a2z-hub-nav" aria-label="A2Z Field Guides Navigation">\n'
        f'  <div class="a2z-hub-nav-inner">\n'
        f'    <a class="{brand_cls}" href="{brand_href}">&#8962; A2Z Hub</a>\n'
        f'    <div class="a2z-hub-links">\n'
        f"{links_html}\n"
        f"    </div>\n"
        f"  </div>\n"
        f"</nav>\n"
        f'<script defer src="{root_prefix}shared/hub-nav.js"></script>\n'
        f"{NAV_END}"
    )


def inject_topic_nav(topic: dict, topics: list[dict]) -> None:
    """Idempotently inject hub-nav.css and the topic switcher navbar into topics/<slug>/index.html."""
    idx_path = ROOT / "topics" / topic["slug"] / "index.html"
    content = idx_path.read_text(encoding="utf-8")

    # 1. Ensure shared/hub-nav.css and shared/focus.css links in <head>
    css_tag = (
        f'{CSS_MARKER}\n'
        f'  <link rel="stylesheet" href="../../shared/hub-nav.css">\n'
        f'  <link rel="stylesheet" href="../../shared/focus.css">'
    )
    if CSS_MARKER in content:
        content = re.sub(
            rf"{re.escape(CSS_MARKER)}\s*<link[^>]*hub-nav\.css[^>]*>(?:\s*<link[^>]*focus\.css[^>]*>)?",
            css_tag,
            content,
            count=1,
        )
    else:
        content = re.sub(r"</head>", f"  {css_tag}\n</head>", content, count=1, flags=re.I)

    # 2. Inject or replace nav right after <body>
    nav_html = render_nav(topics, active_slug=topic["slug"], root_prefix="../../")
    if NAV_START in content and NAV_END in content:
        content = re.sub(
            rf"{re.escape(NAV_START)}.*?{re.escape(NAV_END)}",
            nav_html,
            content,
            count=1,
            flags=re.S,
        )
    else:
        content = re.sub(r"(<body[^>]*>)", rf"\1\n{nav_html}", content, count=1, flags=re.I)

    idx_path.write_text(content, encoding="utf-8")


def build_hub_index(topics: list[dict]) -> dict[str, list[list[str]]]:
    """Generate the centralized root index.html landing page and return extracted chapter index."""
    categories = []
    for t in topics:
        if t["category"] not in categories:
            categories.append(t["category"])

    total_chapters = sum(t.get("chapters", 0) for t in topics)
    total_widgets = sum(t.get("vizWidgets", 0) for t in topics)

    filter_btns = [
        '      <button class="cat-btn is-active" data-cat="all" type="button" aria-pressed="true">All Topics</button>'
    ]
    for cat in categories:
        esc = html.escape(cat)
        filter_btns.append(
            f'      <button class="cat-btn" data-cat="{esc}" type="button" aria-pressed="false">{esc}</button>'
        )

    chapter_index: dict[str, list[list[str]]] = {}
    card_search_blobs: dict[str, str] = {}
    cards = []

    for t in topics:
        slug = t["slug"]
        topic_html = (ROOT / "topics" / slug / "index.html").read_text(encoding="utf-8")
        chapters = extract_topic_chapters(topic_html)
        chapter_index[slug] = chapters

        cat = html.escape(t["category"])
        title = html.escape(t["title"])
        desc = html.escape(t["description"])
        ver = html.escape(t["styleVersion"].upper())
        ch = t.get("chapters", 0)
        vz = t.get("vizWidgets", 0)

        meta_search_blob = " ".join(
            [
                t["shortTitle"],
                t["title"],
                t["description"],
                t["category"],
            ]
        ).lower()
        chapter_search_terms = " ".join(
            f"{c[2]} {c[3] if len(c) > 3 else ''}".strip() for c in chapters
        ).lower()
        card_search_blobs[slug] = f"{meta_search_blob} {chapter_search_terms}".strip()
        escaped_search = html.escape(meta_search_blob, quote=True)

        cards.append(
            f'    <article class="topic-card" data-slug="{html.escape(slug)}" '
            f'data-cat="{cat}" data-search="{escaped_search}">\n'
            f'      <div class="card-top">\n'
            f'        <span class="card-cat">{cat}</span>\n'
            f'        <span class="card-ver">{ver}</span>\n'
            f'      </div>\n'
            f'      <h2><a class="card-primary-link" href="topics/{slug}/index.html">{title}</a></h2>\n'
            f'      <p class="card-desc">{desc}</p>\n'
            f'      <div class="card-matches" hidden></div>\n'
            f'      <div class="card-meta">\n'
            f'        <span>{ch} chapters</span>\n'
            f'        <span>&middot;</span>\n'
            f'        <span>{vz} interactive figures</span>\n'
            f'        <span class="card-arrow" aria-hidden="true">Open &rarr;</span>\n'
            f'      </div>\n'
            f'    </article>'
        )

    validate_search_examples(PLACEHOLDER_EXAMPLES, card_search_blobs, label="search placeholder")
    validate_search_examples(EMPTY_STATE_SUGGESTIONS, card_search_blobs, label="empty-state suggestion")

    placeholder_text = (
        f"Search topics, concepts (e.g. {', '.join(PLACEHOLDER_EXAMPLES)})..."
    )
    suggestion_btns = [
        f'        <button class="suggestion-btn" type="button" data-query="{html.escape(ex, quote=True)}">{html.escape(ex)}</button>'
        for ex in EMPTY_STATE_SUGGESTIONS
    ]
    chapter_index_json = json.dumps(chapter_index, ensure_ascii=False, separators=(",", ":")).replace(
        "</", "<\\/"
    )

    nav_html = render_nav(topics, active_slug=None, root_prefix="")

    page = f"""<!doctype html>
<html lang="en">
<head>
  <meta charset="utf-8">
  <meta name="viewport" content="width=device-width, initial-scale=1, viewport-fit=cover">
  <title>A2Z Field Guides — Centralized Interactive Learning Hub</title>
  <meta name="description" content="Unified interactive engineering and quantitative field guides: Computer Architecture, OS, Performance, Networks, GC, Storage, Erasure Coding, Distributed Systems, System Design, and CFA L2 Quants.">
  <link rel="preconnect" href="https://fonts.googleapis.com">
  <link rel="preconnect" href="https://fonts.gstatic.com" crossorigin>
  <link href="https://fonts.googleapis.com/css2?family=Bricolage+Grotesque:opsz,wght@12..96,600..800&family=IBM+Plex+Mono:wght@400;500;600&family=IBM+Plex+Sans:wght@400;500;600;700&display=swap" rel="stylesheet">
  <link rel="stylesheet" href="shared/hub-nav.css">
  <link rel="stylesheet" href="shared/focus.css">
  <meta name="color-scheme" content="light dark">
  <script>
  {{
    const saved = localStorage.getItem("os-theme");
    if (saved) document.documentElement.setAttribute("data-theme", saved);
  }}
  </script>
  <style>
    :root {{
      --bg: #f8fafc;
      --surface: #ffffff;
      --surface-inset: #f2f4f7;
      --text: #0f172a;
      --muted: #475569;
      --border: rgba(15, 23, 42, 0.12);
      --border-subtle: rgba(15, 23, 42, 0.08);
      --accent: #2563eb;
      --accent-fg: #ffffff;
      --accent-soft: rgba(37, 99, 235, 0.1);
      --shadow: 0 4px 18px rgba(15, 23, 42, 0.05);
    }}
    :root[data-theme="dark"] {{
      --bg: #0b1120;
      --surface: #111827;
      --surface-inset: rgba(148, 163, 184, 0.08);
      --text: #f8fafc;
      --muted: #94a3b8;
      --border: rgba(148, 163, 184, 0.18);
      --border-subtle: rgba(148, 163, 184, 0.12);
      --accent: #60a5fa;
      --accent-fg: #0b1120;
      --accent-soft: rgba(96, 165, 250, 0.14);
      --shadow: 0 6px 24px rgba(0, 0, 0, 0.35);
    }}
    @media (prefers-color-scheme: dark) {{
      :root:not([data-theme="light"]) {{
        --bg: #0b1120;
        --surface: #111827;
        --surface-inset: rgba(148, 163, 184, 0.08);
        --text: #f8fafc;
        --muted: #94a3b8;
        --border: rgba(148, 163, 184, 0.18);
        --border-subtle: rgba(148, 163, 184, 0.12);
        --accent: #60a5fa;
        --accent-fg: #0b1120;
        --accent-soft: rgba(96, 165, 250, 0.14);
        --shadow: 0 6px 24px rgba(0, 0, 0, 0.35);
      }}
    }}
    * {{ box-sizing: border-box; }}
    body {{
      margin: 0;
      background: var(--bg);
      color: var(--text);
      font-family: "IBM Plex Sans", -apple-system, BlinkMacSystemFont, "Segoe UI", sans-serif;
      line-height: 1.5;
    }}
    :focus-visible {{
      outline: 2px solid var(--accent);
      outline-offset: 2px;
    }}
    .wrap {{
      max-width: 1240px;
      margin: 0 auto;
      padding: 36px 20px 64px;
    }}
    .hub-header {{
      display: flex;
      justify-content: space-between;
      align-items: flex-start;
      gap: 16px;
      flex-wrap: wrap;
      margin-bottom: 24px;
    }}
    .eyebrow {{
      margin: 0 0 8px;
      font-family: "IBM Plex Mono", ui-monospace, monospace;
      font-size: 12px;
      font-weight: 600;
      letter-spacing: 0.08em;
      text-transform: uppercase;
      color: var(--accent);
    }}
    h1 {{
      margin: 0 0 10px;
      font-family: "Bricolage Grotesque", sans-serif;
      font-size: clamp(28px, 4vw, 44px);
      line-height: 1.08;
      letter-spacing: -0.02em;
    }}
    .lede {{
      margin: 0;
      max-width: 68ch;
      color: var(--muted);
      font-size: 16px;
    }}
    .theme-btn {{
      padding: 8px 14px;
      border-radius: 8px;
      border: 1px solid var(--border);
      background: var(--surface);
      color: var(--text);
      font-family: "IBM Plex Mono", monospace;
      font-size: 12px;
      font-weight: 600;
      cursor: pointer;
    }}
    .stats {{
      display: flex;
      gap: 12px;
      flex-wrap: wrap;
      margin: 20px 0 24px;
    }}
    .stat {{
      padding: 10px 14px;
      border-radius: 10px;
      border: 1px solid var(--border);
      background: var(--surface);
      font-family: "IBM Plex Mono", monospace;
      font-size: 12px;
      color: var(--muted);
    }}
    .stat strong {{
      color: var(--text);
      margin-right: 4px;
    }}
    .controls {{
      display: flex;
      gap: 12px;
      flex-wrap: wrap;
      align-items: center;
      margin-bottom: 14px;
    }}
    .search-wrap {{
      position: relative;
      flex: 1;
      min-width: 240px;
      display: flex;
      align-items: center;
    }}
    .search-icon {{
      position: absolute;
      left: 13px;
      width: 16px;
      height: 16px;
      color: var(--muted);
      pointer-events: none;
    }}
    .search-input {{
      width: 100%;
      padding: 10px 36px 10px 38px;
      border-radius: 10px;
      border: 1px solid var(--border);
      background: var(--surface);
      color: var(--text);
      font-family: inherit;
      font-size: 14px;
      transition: border-color 140ms ease, box-shadow 140ms ease;
    }}
    .search-input:focus {{
      border-color: var(--accent);
      box-shadow: 0 0 0 3px var(--accent-soft);
      outline: none;
    }}
    .search-input::-webkit-search-cancel-button {{
      -webkit-appearance: none;
      appearance: none;
    }}
    .search-clear-btn {{
      position: absolute;
      right: 8px;
      display: inline-flex;
      align-items: center;
      justify-content: center;
      width: 26px;
      height: 26px;
      padding: 0;
      border: none;
      border-radius: 6px;
      background: transparent;
      color: var(--muted);
      cursor: pointer;
      font-size: 16px;
      line-height: 1;
    }}
    .search-clear-btn:hover {{
      background: var(--surface-inset);
      color: var(--text);
    }}
    .search-clear-btn[hidden] {{ display: none; }}
    .cat-filters {{
      display: flex;
      gap: 6px;
      flex-wrap: wrap;
    }}
    .cat-btn {{
      padding: 7px 12px;
      border-radius: 999px;
      border: 1px solid var(--border);
      background: var(--surface);
      color: var(--muted);
      font-family: "IBM Plex Mono", monospace;
      font-size: 12px;
      font-weight: 500;
      cursor: pointer;
      transition: background-color 120ms ease, color 120ms ease, border-color 120ms ease;
    }}
    .cat-btn:hover {{
      color: var(--text);
      border-color: var(--accent);
    }}
    .cat-btn.is-active {{
      background: var(--accent);
      color: var(--accent-fg);
      border-color: var(--accent);
      font-weight: 600;
    }}
    .results-bar {{
      display: flex;
      align-items: center;
      justify-content: space-between;
      gap: 12px;
      flex-wrap: wrap;
      padding: 10px 0 12px;
      margin-bottom: 20px;
      border-bottom: 1px solid var(--border-subtle);
    }}
    .results-status {{
      margin: 0;
      font-family: "IBM Plex Mono", monospace;
      font-size: 12px;
      color: var(--muted);
    }}
    .clear-filters-btn {{
      padding: 2px 4px;
      border: none;
      border-radius: 4px;
      background: transparent;
      color: var(--accent);
      font-family: "IBM Plex Mono", monospace;
      font-size: 12px;
      font-weight: 600;
      cursor: pointer;
    }}
    .clear-filters-btn:hover {{
      text-decoration: underline;
    }}
    .clear-filters-btn[hidden] {{ display: none; }}
    .grid {{
      display: grid;
      grid-template-columns: repeat(auto-fill, minmax(310px, 1fr));
      gap: 16px;
    }}
    .grid[hidden] {{ display: none; }}
    .topic-card {{
      position: relative;
      display: flex;
      flex-direction: column;
      padding: 20px;
      border-radius: 14px;
      border: 1px solid var(--border);
      background: var(--surface);
      color: inherit;
      box-shadow: var(--shadow);
      transition: transform 140ms ease, border-color 140ms ease, box-shadow 140ms ease;
    }}
    .topic-card:hover {{
      transform: translateY(-2px);
      border-color: var(--accent);
    }}
    .topic-card[hidden] {{ display: none; }}
    .card-top {{
      display: flex;
      justify-content: space-between;
      align-items: center;
      margin-bottom: 10px;
    }}
    .card-cat {{
      font-family: "IBM Plex Mono", monospace;
      font-size: 11px;
      font-weight: 600;
      text-transform: uppercase;
      letter-spacing: 0.05em;
      color: var(--accent);
      background: var(--accent-soft);
      padding: 3px 8px;
      border-radius: 999px;
    }}
    .card-ver {{
      font-family: "IBM Plex Mono", monospace;
      font-size: 10px;
      color: var(--muted);
    }}
    .topic-card h2 {{
      margin: 0 0 8px;
      font-family: "Bricolage Grotesque", sans-serif;
      font-size: 20px;
      line-height: 1.2;
    }}
    .card-primary-link {{
      color: inherit;
      text-decoration: none;
    }}
    .card-primary-link::after {{
      content: "";
      position: absolute;
      inset: 0;
      z-index: 1;
      border-radius: 14px;
    }}
    .card-primary-link:focus-visible {{
      outline: none;
    }}
    .card-primary-link:focus-visible::after {{
      inset: -1px;
      border: 1px solid var(--accent);
      box-shadow: 0 0 0 3px var(--accent-soft);
    }}
    .card-desc {{
      margin: 0 0 16px;
      color: var(--muted);
      font-size: 13.5px;
      flex: 1;
    }}
    .card-matches {{
      position: relative;
      z-index: 2;
      margin: 0 0 16px;
      padding: 12px 14px;
      border-radius: 10px;
      border: 1px solid var(--border);
      background: var(--surface-inset);
    }}
    .card-matches[hidden] {{ display: none; }}
    .card-matches-label {{
      margin: 0 0 8px;
      font-family: "IBM Plex Mono", monospace;
      font-size: 10.5px;
      font-weight: 600;
      letter-spacing: 0.05em;
      text-transform: uppercase;
      color: var(--muted);
    }}
    .card-matches-list {{
      display: flex;
      flex-direction: column;
      gap: 6px;
    }}
    .chapter-match-link {{
      display: inline-flex;
      align-items: baseline;
      gap: 4px;
      font-family: "IBM Plex Mono", monospace;
      font-size: 12px;
      font-weight: 500;
      line-height: 1.4;
      color: var(--accent);
      text-decoration: none;
      border-radius: 4px;
    }}
    .chapter-match-link:hover {{
      text-decoration: underline;
    }}
    .card-matches-more {{
      margin: 8px 0 0;
      font-family: "IBM Plex Mono", monospace;
      font-size: 11px;
      color: var(--muted);
    }}
    .card-meta {{
      display: flex;
      align-items: center;
      gap: 8px;
      font-family: "IBM Plex Mono", monospace;
      font-size: 11.5px;
      color: var(--muted);
      padding-top: 12px;
      border-top: 1px solid var(--border);
    }}
    .card-arrow {{
      margin-left: auto;
      color: var(--accent);
      font-weight: 600;
    }}
    .empty-state {{
      padding: 40px 24px;
      border-radius: 14px;
      border: 1px dashed var(--border);
      background: var(--surface);
      text-align: center;
      box-shadow: var(--shadow);
    }}
    .empty-state[hidden] {{ display: none; }}
    .empty-state h2 {{
      margin: 0 0 8px;
      font-family: "Bricolage Grotesque", sans-serif;
      font-size: 22px;
      line-height: 1.2;
    }}
    .empty-state-message {{
      margin: 0 auto 20px;
      max-width: 56ch;
      color: var(--muted);
      font-size: 14px;
    }}
    .empty-suggestions-label {{
      margin: 0 0 10px;
      font-family: "IBM Plex Mono", monospace;
      font-size: 11px;
      font-weight: 600;
      letter-spacing: 0.05em;
      text-transform: uppercase;
      color: var(--muted);
    }}
    .empty-suggestions {{
      display: flex;
      justify-content: center;
      flex-wrap: wrap;
      gap: 8px;
      margin-bottom: 22px;
    }}
    .suggestion-btn {{
      padding: 6px 12px;
      border-radius: 999px;
      border: 1px solid var(--border);
      background: var(--surface-inset);
      color: var(--accent);
      font-family: "IBM Plex Mono", monospace;
      font-size: 12px;
      font-weight: 500;
      cursor: pointer;
      transition: background-color 120ms ease, border-color 120ms ease;
    }}
    .suggestion-btn:hover {{
      background: var(--accent-soft);
      border-color: var(--accent);
    }}
    .empty-reset-btn {{
      padding: 9px 18px;
      border-radius: 10px;
      border: 1px solid var(--accent);
      background: var(--accent);
      color: var(--accent-fg);
      font-family: "IBM Plex Mono", monospace;
      font-size: 12.5px;
      font-weight: 600;
      cursor: pointer;
      transition: opacity 120ms ease;
    }}
    .empty-reset-btn:hover {{
      opacity: 0.92;
    }}
    .hub-footer {{
      margin-top: 40px;
      padding-top: 20px;
      border-top: 1px solid var(--border);
      font-size: 13px;
      color: var(--muted);
      display: flex;
      justify-content: space-between;
      flex-wrap: wrap;
      gap: 8px;
    }}
    .hub-footer a {{ color: var(--accent); text-decoration: none; }}
  </style>
</head>
<body>
{nav_html}
  <main class="wrap">
    <header class="hub-header">
      <div>
        <p class="eyebrow">Centralized Interactive Curriculum</p>
        <h1>A2Z Field Guides</h1>
        <p class="lede">Ten static, interactive deep-dive guides unified under one shared template, asset layer, and navigation bar. Switch between topics from anywhere without losing context.</p>
      </div>
      <button id="hub-theme-toggle" class="theme-btn" type="button">Theme</button>
    </header>

    <section class="stats" aria-label="Curriculum statistics">
      <div class="stat"><strong>{len(topics)}</strong>Topics</div>
      <div class="stat"><strong>{total_chapters}</strong>Chapters</div>
      <div class="stat"><strong>{total_widgets}</strong>Interactive Figures</div>
      <div class="stat"><strong>1</strong>Shared Asset Tier (v2)</div>
    </section>

    <section class="controls" aria-label="Filter topics">
      <div class="search-wrap">
        <svg class="search-icon" viewBox="0 0 20 20" fill="none" aria-hidden="true">
          <circle cx="9" cy="9" r="6" stroke="currentColor" stroke-width="1.75"/>
          <path d="M13.5 13.5L17.5 17.5" stroke="currentColor" stroke-width="1.75" stroke-linecap="round"/>
        </svg>
        <input id="hub-search" class="search-input" type="search" aria-label="Search topics and chapters" placeholder="{html.escape(placeholder_text, quote=True)}" autocomplete="off">
        <button id="hub-search-clear" class="search-clear-btn" type="button" aria-label="Clear search" hidden>&times;</button>
      </div>
      <div class="cat-filters" role="group" aria-label="Category filter">
{chr(10).join(filter_btns)}
      </div>
    </section>

    <div class="results-bar">
      <p id="hub-results-status" class="results-status" role="status" aria-live="polite" aria-atomic="true">Showing {len(topics)} of {len(topics)} topics</p>
      <button id="hub-clear-filters" class="clear-filters-btn" type="button" hidden>Clear filters</button>
    </div>

    <section class="grid" id="topic-grid">
{chr(10).join(cards)}
    </section>

    <section id="empty-state" class="empty-state" aria-labelledby="empty-state-title" hidden>
      <h2 id="empty-state-title">No matching topics or chapters</h2>
      <p id="empty-state-message" class="empty-state-message">No guides matched your current filters.</p>
      <p class="empty-suggestions-label">Try a verified concept</p>
      <div class="empty-suggestions">
{chr(10).join(suggestion_btns)}
      </div>
      <button id="empty-clear-filters" class="empty-reset-btn" type="button">Clear Filters</button>
    </section>

    <footer class="hub-footer">
      <span>Generated from <code>topics.json</code> via <code>scripts/build_hub.py</code></span>
      <span><a href="https://github.com/deepshah08/a2z">github.com/deepshah08/a2z</a></span>
    </footer>
  </main>

  <script id="hub-chapter-index" type="application/json">{chapter_index_json}</script>
  <script>
    const root = document.documentElement;
    const tbtn = document.getElementById("hub-theme-toggle");
    const isDark = () => root.getAttribute("data-theme") === "dark" ||
      (!root.getAttribute("data-theme") && window.matchMedia("(prefers-color-scheme: dark)").matches);
    const syncBtn = () => {{ tbtn.textContent = isDark() ? "Light Mode" : "Dark Mode"; }};
    syncBtn();
    tbtn.addEventListener("click", () => {{
      const next = isDark() ? "light" : "dark";
      root.setAttribute("data-theme", next);
      localStorage.setItem("os-theme", next);
      syncBtn();
    }});

    const chapterIndexEl = document.getElementById("hub-chapter-index");
    const chapterIndex = chapterIndexEl ? JSON.parse(chapterIndexEl.textContent) : {{}};
    const search = document.getElementById("hub-search");
    const clearSearchBtn = document.getElementById("hub-search-clear");
    const clearFiltersBtn = document.getElementById("hub-clear-filters");
    const emptyClearBtn = document.getElementById("empty-clear-filters");
    const resultsStatus = document.getElementById("hub-results-status");
    const topicGrid = document.getElementById("topic-grid");
    const emptyState = document.getElementById("empty-state");
    const emptyMessage = document.getElementById("empty-state-message");
    const cards = Array.from(document.querySelectorAll(".topic-card"));
    const buttons = Array.from(document.querySelectorAll(".cat-btn"));
    const suggestionButtons = Array.from(document.querySelectorAll(".suggestion-btn"));
    const totalTopics = cards.length;
    const MAX_CHAPTER_MATCHES = 3;
    let activeCat = "all";

    cards.forEach((c) => {{
      const chapters = chapterIndex[c.dataset.slug] || [];
      const chapterTerms = chapters.map((ch) => `${{ch[2]}} ${{ch[3] || ""}}`).join(" ").toLowerCase();
      c.dataset.search = `${{c.dataset.search || ""}} ${{chapterTerms}}`.trim();
    }});

    const syncCategoryButtons = () => {{
      buttons.forEach((btn) => {{
        const active = btn.dataset.cat === activeCat;
        btn.classList.toggle("is-active", active);
        btn.setAttribute("aria-pressed", active ? "true" : "false");
      }});
    }};

    const renderChapterMatches = (card, queryLower) => {{
      const box = card.querySelector(".card-matches");
      if (!box) return;
      box.textContent = "";
      if (!queryLower) {{
        box.hidden = true;
        return;
      }}
      const slug = card.dataset.slug;
      const chapters = chapterIndex[slug] || [];
      const matches = chapters.filter((ch) => {{
        const hay = `${{ch[2]}} ${{ch[3] || ""}} ch ${{ch[1]}}`.toLowerCase();
        return hay.includes(queryLower);
      }});
      if (matches.length === 0) {{
        box.hidden = true;
        return;
      }}

      const label = document.createElement("p");
      label.className = "card-matches-label";
      label.textContent = "Matching Chapters";
      box.appendChild(label);

      const list = document.createElement("div");
      list.className = "card-matches-list";
      matches.slice(0, MAX_CHAPTER_MATCHES).forEach((ch) => {{
        const link = document.createElement("a");
        link.className = "chapter-match-link";
        link.href = `topics/${{slug}}/index.html#${{ch[0]}}`;
        link.textContent = `Ch ${{ch[1]}} · ${{ch[2]}} →`;
        list.appendChild(link);
      }});
      box.appendChild(list);

      if (matches.length > MAX_CHAPTER_MATCHES) {{
        const more = document.createElement("p");
        more.className = "card-matches-more";
        more.textContent = `+${{matches.length - MAX_CHAPTER_MATCHES}} more`;
        box.appendChild(more);
      }}
      box.hidden = false;
    }};

    const applyFilter = () => {{
      const rawQ = search.value.trim();
      const q = rawQ.toLowerCase();
      let visibleCount = 0;

      cards.forEach((c) => {{
        const matchCat = activeCat === "all" || c.dataset.cat === activeCat;
        const matchQ = !q || c.dataset.search.includes(q);
        const visible = matchCat && matchQ;
        c.hidden = !visible;
        if (visible) {{
          visibleCount += 1;
          renderChapterMatches(c, q);
        }} else {{
          renderChapterMatches(c, "");
        }}
      }});

      clearSearchBtn.hidden = search.value.length === 0;
      clearFiltersBtn.hidden = !rawQ && activeCat === "all";

      let statusText = `Showing ${{visibleCount}} of ${{totalTopics}} topics`;
      if (rawQ) statusText += ` for "${{rawQ}}"`;
      if (activeCat !== "all") statusText += ` in ${{activeCat}}`;
      resultsStatus.textContent = statusText;

      const isEmpty = visibleCount === 0;
      topicGrid.hidden = isEmpty;
      emptyState.hidden = !isEmpty;
      if (isEmpty) {{
        if (rawQ && activeCat !== "all") {{
          emptyMessage.textContent = `No topics or chapters matched "${{rawQ}}" in ${{activeCat}}. Try another concept or reset your filters to view all ${{totalTopics}} guides.`;
        }} else if (rawQ) {{
          emptyMessage.textContent = `No topics or chapters matched "${{rawQ}}". Try one of the verified concepts below or clear filters to browse all ${{totalTopics}} guides.`;
        }} else {{
          emptyMessage.textContent = `No topics found in ${{activeCat}}. Reset your filters to browse all ${{totalTopics}} guides.`;
        }}
      }}
    }};

    const resetFilters = () => {{
      search.value = "";
      activeCat = "all";
      syncCategoryButtons();
      applyFilter();
      search.focus();
    }};

    search.addEventListener("input", applyFilter);
    clearSearchBtn.addEventListener("click", () => {{
      search.value = "";
      applyFilter();
      search.focus();
    }});
    clearFiltersBtn.addEventListener("click", resetFilters);
    emptyClearBtn.addEventListener("click", resetFilters);

    buttons.forEach((b) => {{
      b.addEventListener("click", () => {{
        activeCat = b.dataset.cat;
        syncCategoryButtons();
        applyFilter();
      }});
    }});

    suggestionButtons.forEach((btn) => {{
      btn.addEventListener("click", () => {{
        search.value = btn.dataset.query || "";
        activeCat = "all";
        syncCategoryButtons();
        applyFilter();
        search.focus();
      }});
    }});

    applyFilter();
  </script>
</body>
</html>
"""
    (ROOT / "index.html").write_text(page, encoding="utf-8")
    return chapter_index


def main() -> None:
    data = json.loads(MANIFEST_PATH.read_text(encoding="utf-8"))
    topics = data["topics"]
    validate_canvas_accessibility(topics)
    chapter_index = build_hub_index(topics)
    total_indexed = sum(len(v) for v in chapter_index.values())
    for t in topics:
        inject_topic_nav(t, topics)
    print(
        f"Built root index.html ({total_indexed} indexed chapters) and injected switcher navbars across {len(topics)} topics."
    )


if __name__ == "__main__":
    main()
