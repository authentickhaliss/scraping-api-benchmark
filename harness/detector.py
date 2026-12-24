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
    """Strips <script>, <style>, and <noscript> content while preserving visible text and title."""

    def __init__(self) -> None:
        super().__init__(convert_charrefs=True)
        self._ignored_depth = 0
        self._in_title = False
        self._chunks: list[str] = []
        self._title_chunks: list[str] = []

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        lower_tag = tag.lower()
        if lower_tag in IGNORED_TAGS:
            self._ignored_depth += 1
        elif lower_tag == "title" and self._ignored_depth == 0:
            self._in_title = True
            self._chunks.append(" ")
        elif self._ignored_depth == 0 and lower_tag in BLOCK_LEVEL_TAGS:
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
        if self._ignored_depth == 0 and lower_tag in BLOCK_LEVEL_TAGS:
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


def extract_text_and_title(body: str) -> tuple[str, str]:
    """Extract (visible_text, title_text) from HTML or plain/markdown text."""
    if not body:
        return ("", "")
    extractor = _VisibleTextExtractor()
    extractor.feed(body)
    extractor.close()
    return (extractor.get_text(), extractor.get_title())


def extract_visible_text(body: str) -> str:
    """Extract visible plain text from HTML or plain/markdown text."""
    text, _ = extract_text_and_title(body)
    return text


def evaluate_response(
    body: str,
    http_status: int | None,
    url_entry: dict,
    error: str | None = None,
) -> dict:
    """Classify an API response into clean, soft_block, or hard_error metadata."""
    safe_body = body or ""
    content_bytes = len(safe_body.encode("utf-8", errors="replace"))
    visible_text, title_text = extract_text_and_title(safe_body)
    word_count = len(visible_text.split())

    visible_lower = visible_text.lower()
    title_lower = title_text.lower()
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

    min_word_count = int(url_entry.get("min_word_count", 0))

    # Tier 1: Interstitial signatures always indicate a soft-block, even if markers match.
    for sig in INTERSTITIAL_TEXT_SIGNATURES:
        if sig in visible_lower or sig in title_lower:
            return {
                "status": "soft_block",
                "clean": False,
                "block_reason": f"block_signature:{sig}",
                "word_count": word_count,
                "matched_markers": matched_markers,
                "content_bytes": content_bytes,
            }

    for sig in INTERSTITIAL_DOM_SIGNATURES:
        if sig in body_lower:
            return {
                "status": "soft_block",
                "clean": False,
                "block_reason": f"block_signature:{sig}",
                "word_count": word_count,
                "matched_markers": matched_markers,
                "content_bytes": content_bytes,
            }

    # Tier 2: Embeddable tokens only trigger soft_block when paired with block-page traits.
    short_page_threshold = max(min_word_count, EMBEDDABLE_MIN_SAFE_WORD_COUNT)
    for token in EMBEDDABLE_BLOCK_TOKENS:
        if token in visible_lower or token in body_lower:
            if (
                token in title_lower
                or word_count < short_page_threshold
                or len(matched_markers) == 0
            ):
                return {
                    "status": "soft_block",
                    "clean": False,
                    "block_reason": f"block_signature:{token}",
                    "word_count": word_count,
                    "matched_markers": matched_markers,
                    "content_bytes": content_bytes,
                }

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
