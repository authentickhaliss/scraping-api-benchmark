"""Deterministic soft-block and clean-page detector using Python stdlib html.parser."""

from __future__ import annotations

from html.parser import HTMLParser
import re

_HTML_DOC_RE = re.compile(
    r"<(?:!doctype\s+html|html|head|body|div|p|h[1-6]|section|article|main|span|ul|ol|li|table|title|script|style)\b",
    re.IGNORECASE,
)
_MD_AUTOLINK_RE = re.compile(r"<((?:https?://|mailto:)[^>\s]+)>", re.IGNORECASE)
_MD_IMAGE_RE = re.compile(r"!\[([^\]]*)\]\([^)]+\)")
_MD_LINK_RE = re.compile(r"\[([^\]]+)\]\([^)]+\)")
_MD_HEADING_PREFIX_RE = re.compile(r"(?m)^\s{0,3}#{1,6}\s+")
_MD_LEADING_H1_RE = re.compile(r"(?m)^\s{0,3}#\s+(.+?)\s*$")
_MD_LIST_PREFIX_RE = re.compile(r"(?m)^\s{0,3}(?:[-*+]|\d+[.)])\s+")
_MD_BLOCKQUOTE_RE = re.compile(r"(?m)^\s{0,3}>\s?")
_MD_FENCE_RE = re.compile(r"(?m)^\s{0,3}```.*$")
_MD_HR_RE = re.compile(r"(?m)^\s{0,3}(?:[-*_]\s*){3,}$")
_MD_INLINE_SYNTAX_RE = re.compile(r"(\*\*|__|~~|`)")
_MD_EMPHASIS_RE = re.compile(r"(?<!\w)[*_]([^*_\n]+)[*_](?!\w)")

IGNORED_TAGS: frozenset[str] = frozenset({"script", "style", "noscript"})

BLOCK_LEVEL_TAGS: frozenset[str] = frozenset(
    {
        "article",
        "aside",
        "blockquote",
        "br",
        "button",
        "dd",
        "div",
        "dt",
        "footer",
        "h1",
        "h2",
        "h3",
        "h4",
        "h5",
        "h6",
        "header",
        "hr",
        "label",
        "li",
        "main",
        "nav",
        "ol",
        "option",
        "p",
        "pre",
        "section",
        "table",
        "td",
        "th",
        "title",
        "tr",
        "ul",
    }
)

# Tier 1: Interstitial wall signatures (always soft_block, even if expected markers match).
INTERSTITIAL_TEXT_SIGNATURES: tuple[str, ...] = (
    "just a moment...",
    "attention required! | cloudflare",
    "verify you are human",
    "please verify you are a human",
    "enable javascript and cookies to continue",
    "checking your browser before accessing",
    "pardon our interruption",
)

INTERSTITIAL_DOM_SIGNATURES: tuple[str, ...] = (
    "cf-browser-verification",
    'id="challenge-running"',
    "px-captcha",
    "dd-captcha",
)

INTERSTITIAL_BLOCK_SIGNATURES: tuple[str, ...] = (
    *INTERSTITIAL_TEXT_SIGNATURES,
    *INTERSTITIAL_DOM_SIGNATURES,
)

# Tier 2: Tokens that legitimately appear inside dormant scripts/config on full pages;
# only classify as soft_block when accompanied by block-page characteristics.
EMBEDDABLE_BLOCK_TOKENS: tuple[str, ...] = (
    "hcaptcha",
    "g-recaptcha",
    "datadome",
    "access denied",
)

EMBEDDABLE_MIN_SAFE_WORD_COUNT = 250


class _VisibleTextExtractor(HTMLParser):
    """Strips <script>, <style>, and <noscript> content while preserving visible text, title, and non-ignored DOM tags."""

    def __init__(self) -> None:
        super().__init__(convert_charrefs=True)
        self._ignored_depth = 0
        self._in_title = False
        self._chunks: list[str] = []
        self._title_chunks: list[str] = []
        self._dom_chunks: list[str] = []

    def _record_dom_tag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        if not attrs:
            self._dom_chunks.append(f"<{tag}>")
            return
        attr_parts = [
            f'{k}="{v}"' if v is not None else k
            for k, v in attrs
        ]
        self._dom_chunks.append(f"<{tag} {' '.join(attr_parts)}>")

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        lower_tag = tag.lower()
        if lower_tag in IGNORED_TAGS:
            self._ignored_depth += 1
        elif lower_tag == "title" and self._ignored_depth == 0:
            self._in_title = True
            self._chunks.append(" ")
            self._record_dom_tag(lower_tag, attrs)
        elif self._ignored_depth == 0:
            self._record_dom_tag(lower_tag, attrs)
            if lower_tag in BLOCK_LEVEL_TAGS:
                self._chunks.append(" ")

    def handle_endtag(self, tag: str) -> None:
        lower_tag = tag.lower()
        if lower_tag in IGNORED_TAGS and self._ignored_depth > 0:
            self._ignored_depth -= 1
        elif lower_tag == "title" and self._in_title:
            self._in_title = False
            self._chunks.append(" ")
        elif self._ignored_depth == 0 and lower_tag in BLOCK_LEVEL_TAGS:
            self._chunks.append(" ")

    def handle_startendtag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        lower_tag = tag.lower()
        if self._ignored_depth == 0:
            self._record_dom_tag(lower_tag, attrs)
            if lower_tag in BLOCK_LEVEL_TAGS:
                self._chunks.append(" ")

    def handle_data(self, data: str) -> None:
        if self._ignored_depth == 0 and data:
            self._chunks.append(data)
            if self._in_title:
                self._title_chunks.append(data)

    def get_text(self) -> str:
        return "".join(self._chunks)

    def get_title(self) -> str:
        return "".join(self._title_chunks).strip()

    def get_dom_markup(self) -> str:
        return " ".join(self._dom_chunks)


def _normalize_markdown_to_text_and_title(body: str) -> tuple[str, str]:
    """Normalize Markdown text so word_count, title, and autolinks match equivalent HTML."""
    heading_match = _MD_LEADING_H1_RE.search(body)
    inferred_title = heading_match.group(1).strip() if heading_match else ""
    inferred_title = _MD_INLINE_SYNTAX_RE.sub("", inferred_title)
    inferred_title = _MD_EMPHASIS_RE.sub(r"\1", inferred_title).strip()

    text = _MD_AUTOLINK_RE.sub(r"\1", body)
    text = _MD_FENCE_RE.sub("", text)
    text = _MD_HR_RE.sub("", text)
    text = _MD_IMAGE_RE.sub(r"\1", text)
    text = _MD_LINK_RE.sub(r"\1", text)
    text = _MD_BLOCKQUOTE_RE.sub("", text)
    text = _MD_HEADING_PREFIX_RE.sub("", text)
    text = _MD_LIST_PREFIX_RE.sub("", text)
    text = _MD_INLINE_SYNTAX_RE.sub("", text)
    text = _MD_EMPHASIS_RE.sub(r"\1", text)
    return (text, inferred_title)


def _extract_text_title_and_dom(body: str) -> tuple[str, str, str]:
    """Extract (visible_text, title_text, non_ignored_dom_markup) from HTML or Markdown."""
    if not body:
        return ("", "", "")
    if not _HTML_DOC_RE.search(body):
        md_text, md_title = _normalize_markdown_to_text_and_title(body)
        return (md_text, md_title, "")
    extractor = _VisibleTextExtractor()
    extractor.feed(body)
    extractor.close()
    return (extractor.get_text(), extractor.get_title(), extractor.get_dom_markup())


def extract_text_and_title(body: str) -> tuple[str, str]:
    """Extract (visible_text, title_text) from HTML or plain/markdown text."""
    text, title, _ = _extract_text_title_and_dom(body)
    return (text, title)


def extract_visible_text(body: str) -> str:
    """Extract visible plain text from HTML or plain/markdown text."""
    text, _ = extract_text_and_title(body)
    return text


def _utf8_byte_offset(haystack: str, needle: str) -> int | None:
    """Return the UTF-8 byte offset of needle in haystack (case-insensitive), or None."""
    idx = haystack.find(needle)
    if idx == -1:
        return None
    return len(haystack[:idx].encode("utf-8", errors="replace"))


def _collapse_ws_lower(text: str) -> str:
    return " ".join(text.split()).lower()


def evaluate_response_with_trace(
    body: str,
    http_status: int | None,
    url_entry: dict,
    error: str | None = None,
) -> dict:
    """Classify an API response and emit a full diagnostic decision trace."""
    safe_body = body or ""
    content_bytes = len(safe_body.encode("utf-8", errors="replace"))
    visible_text, title_text, dom_markup = _extract_text_title_and_dom(safe_body)
    word_count = len(visible_text.split())

    visible_norm = _collapse_ws_lower(visible_text)
    title_norm = _collapse_ws_lower(title_text)
    dom_lower = dom_markup.lower()
    body_lower = safe_body.lower()

    min_word_count = int(url_entry.get("min_word_count", 0))
    expected_markers: list[str] = list(url_entry.get("expected_markers") or [])

    marker_results: list[dict] = []
    matched_markers: list[str] = []
    for marker in expected_markers:
        needle_norm = _collapse_ws_lower(marker)
        needle_raw = marker.lower()
        vis_offset = _utf8_byte_offset(visible_norm, needle_norm) if needle_norm else None
        raw_offset = _utf8_byte_offset(body_lower, needle_raw) if needle_raw else None
        in_vis = vis_offset is not None
        in_raw = raw_offset is not None
        # Match strictly against visible text (never unexecuted <script> or <head> markup).
        is_matched = in_vis
        if is_matched:
            matched_markers.append(marker)
        marker_results.append(
            {
                "marker": marker,
                "matched": is_matched,
                "in_visible_text": in_vis,
                "in_raw_body": in_raw,
                "visible_byte_offset": vis_offset,
                "raw_byte_offset": raw_offset,
            }
        )

    matched_tier1_text = [
        sig
        for sig in INTERSTITIAL_TEXT_SIGNATURES
        if sig in visible_norm or sig in title_norm
    ]
    # Scan only active non-ignored DOM tags/attributes (excludes dormant <style>/<script> rules).
    matched_tier1_dom = [
        sig for sig in INTERSTITIAL_DOM_SIGNATURES if sig in dom_lower
    ]

    short_page_threshold = max(min_word_count, EMBEDDABLE_MIN_SAFE_WORD_COUNT)
    matched_tier2_tokens: list[str] = []
    triggered_tier2_tokens: list[str] = []
    for token in EMBEDDABLE_BLOCK_TOKENS:
        if token in visible_norm or token in dom_lower or token in body_lower:
            matched_tier2_tokens.append(token)
            if (
                token in title_norm
                or word_count < short_page_threshold
                or len(matched_markers) == 0
            ):
                triggered_tier2_tokens.append(token)

    trace = {
        "min_word_count": min_word_count,
        "title": title_text,
        "marker_results": marker_results,
        "block_signatures_tested": {
            "tier1_text": list(INTERSTITIAL_TEXT_SIGNATURES),
            "tier1_dom": list(INTERSTITIAL_DOM_SIGNATURES),
            "tier2_embeddable": list(EMBEDDABLE_BLOCK_TOKENS),
        },
        "block_signatures_matched": {
            "tier1_text": matched_tier1_text,
            "tier1_dom": matched_tier1_dom,
            "tier2_embeddable": matched_tier2_tokens,
            "tier2_triggered": triggered_tier2_tokens,
            "short_page_threshold": short_page_threshold,
        },
        "checks": {
            "no_error": not bool(error),
            "http_200": http_status == 200,
            "no_tier1_block": len(matched_tier1_text) == 0 and len(matched_tier1_dom) == 0,
            "no_tier2_block": len(triggered_tier2_tokens) == 0,
            "meets_min_word_count": word_count >= min_word_count,
            "has_expected_marker": len(matched_markers) > 0,
        },
    }

    if error:
        status = "hard_error"
        clean = False
        block_reason: str | None = f"error:{error}"
    elif http_status != 200:
        status = "hard_error"
        clean = False
        block_reason = f"http_status:{http_status}"
    elif matched_tier1_text:
        status = "soft_block"
        clean = False
        block_reason = f"block_signature:{matched_tier1_text[0]}"
    elif matched_tier1_dom:
        status = "soft_block"
        clean = False
        block_reason = f"block_signature:{matched_tier1_dom[0]}"
    elif triggered_tier2_tokens:
        status = "soft_block"
        clean = False
        block_reason = f"block_signature:{triggered_tier2_tokens[0]}"
    elif word_count < min_word_count:
        status = "soft_block"
        clean = False
        block_reason = "low_word_count"
    elif len(matched_markers) == 0:
        status = "soft_block"
        clean = False
        block_reason = "missing_expected_markers"
    else:
        status = "clean"
        clean = True
        block_reason = None

    return {
        "status": status,
        "clean": clean,
        "block_reason": block_reason,
        "word_count": word_count,
        "matched_markers": matched_markers,
        "content_bytes": content_bytes,
        "trace": trace,
    }


def evaluate_response(
    body: str,
    http_status: int | None,
    url_entry: dict,
    error: str | None = None,
) -> dict:
    """Classify an API response into clean, soft_block, or hard_error metadata."""
    full = evaluate_response_with_trace(
        body=body,
        http_status=http_status,
        url_entry=url_entry,
        error=error,
    )
    return {
        "status": full["status"],
        "clean": full["clean"],
        "block_reason": full["block_reason"],
        "word_count": full["word_count"],
        "matched_markers": full["matched_markers"],
        "content_bytes": full["content_bytes"],
    }
