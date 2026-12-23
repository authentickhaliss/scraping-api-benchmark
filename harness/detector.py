"""Deterministic soft-block and clean-page detector using Python stdlib html.parser."""

from __future__ import annotations

from html.parser import HTMLParser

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

# Auditable, case-insensitive block signatures across Cloudflare, CAPTCHAs, and major WAFs.
BLOCK_SIGNATURES: tuple[str, ...] = (
    # Cloudflare
    "just a moment...",
    "attention required! | cloudflare",
    "cf-browser-verification",
    "/cdn-cgi/challenge-platform/",
    # CAPTCHA challenges
    "verify you are human",
    "please verify you are a human",
    "g-recaptcha",
    "hcaptcha",
    # PerimeterX / DataDome / Akamai / generic WAF denials
    "access denied",
    "enable javascript and cookies to continue",
    "px-captcha",
    "datadome",
)


class _VisibleTextExtractor(HTMLParser):
    """Strips <script>, <style>, and <noscript> content while preserving visible text."""

    def __init__(self) -> None:
        super().__init__(convert_charrefs=True)
        self._ignored_depth = 0
        self._chunks: list[str] = []

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        lower_tag = tag.lower()
        if lower_tag in IGNORED_TAGS:
            self._ignored_depth += 1
        elif self._ignored_depth == 0 and lower_tag in BLOCK_LEVEL_TAGS:
            self._chunks.append(" ")

    def handle_endtag(self, tag: str) -> None:
        lower_tag = tag.lower()
        if lower_tag in IGNORED_TAGS and self._ignored_depth > 0:
            self._ignored_depth -= 1
        elif self._ignored_depth == 0 and lower_tag in BLOCK_LEVEL_TAGS:
            self._chunks.append(" ")

    def handle_startendtag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        lower_tag = tag.lower()
        if self._ignored_depth == 0 and lower_tag in BLOCK_LEVEL_TAGS:
            self._chunks.append(" ")

    def handle_data(self, data: str) -> None:
        if self._ignored_depth == 0 and data:
            self._chunks.append(data)

    def get_text(self) -> str:
        return "".join(self._chunks)


def extract_visible_text(body: str) -> str:
    """Extract visible plain text from HTML or plain/markdown text."""
    if not body:
        return ""
    extractor = _VisibleTextExtractor()
    extractor.feed(body)
    extractor.close()
    return extractor.get_text()


def evaluate_response(
    body: str,
    http_status: int | None,
    url_entry: dict,
    error: str | None = None,
) -> dict:
    """Classify an API response into clean, soft_block, or hard_error metadata."""
    safe_body = body or ""
    content_bytes = len(safe_body.encode("utf-8", errors="replace"))
    visible_text = extract_visible_text(safe_body)
    word_count = len(visible_text.split())

    visible_lower = visible_text.lower()
    body_lower = safe_body.lower()

    expected_markers: list[str] = list(url_entry.get("expected_markers") or [])
    matched_markers = [
        marker
        for marker in expected_markers
        if marker.lower() in visible_lower or marker.lower() in body_lower
    ]

    if error:
        return {
            "status": "hard_error",
            "clean": False,
            "block_reason": f"error:{error}",
            "word_count": word_count,
            "matched_markers": matched_markers,
            "content_bytes": content_bytes,
        }

    if http_status != 200:
        return {
            "status": "hard_error",
            "clean": False,
            "block_reason": f"http_status:{http_status}",
            "word_count": word_count,
            "matched_markers": matched_markers,
            "content_bytes": content_bytes,
        }

    # Zero block signatures is strictly required for clean=True per SPEC.md.
    for sig in BLOCK_SIGNATURES:
        if sig in visible_lower or sig in body_lower:
            return {
                "status": "soft_block",
                "clean": False,
                "block_reason": f"block_signature:{sig}",
                "word_count": word_count,
                "matched_markers": matched_markers,
                "content_bytes": content_bytes,
            }

    min_word_count = int(url_entry.get("min_word_count", 0))
    if word_count < min_word_count:
        return {
            "status": "soft_block",
            "clean": False,
            "block_reason": "low_word_count",
            "word_count": word_count,
            "matched_markers": matched_markers,
            "content_bytes": content_bytes,
        }

    if len(matched_markers) == 0:
        return {
            "status": "soft_block",
            "clean": False,
            "block_reason": "missing_expected_markers",
            "word_count": word_count,
            "matched_markers": matched_markers,
            "content_bytes": content_bytes,
        }

    return {
        "status": "clean",
        "clean": True,
        "block_reason": None,
        "word_count": word_count,
        "matched_markers": matched_markers,
        "content_bytes": content_bytes,
    }
