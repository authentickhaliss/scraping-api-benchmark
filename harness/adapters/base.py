"""Base adapter interface, result dataclass, and credential-safe error handling."""

from __future__ import annotations

from abc import ABC, abstractmethod
import asyncio
import base64
from collections.abc import Iterable, Mapping, Sequence
from dataclasses import dataclass
import math
import os
import re
from typing import Any
import urllib.parse

import httpx

# Uniform 180s client timeout across all HTTP adapters satisfies every vendor's
# documented minimum (including ZenRows >=180s and ScraperAPI >=70s) without
# prematurely aborting slow anti-bot retries asymmetrically.
DEFAULT_TIMEOUT_SECONDS = 180.0
CONNECT_RETRY_DELAYS: tuple[float, ...] = (1.5, 3.0)
_HTML_TAG_RE = re.compile(r"<[^>]+>")

_QUERY_SECRET_RE = re.compile(
    r"((?:api_key|apikey|api_token|token|key|password|secret|authorization)=)[^&\s\"']+",
    re.IGNORECASE,
)
_BEARER_RE = re.compile(r"(Bearer\s+)[A-Za-z0-9._\-~+/]+=*", re.IGNORECASE)
_BASIC_RE = re.compile(r"(Basic\s+)[A-Za-z0-9+/]+=*", re.IGNORECASE)
_COST_HEADER_RE = re.compile(r"credit|cost", re.IGNORECASE)
_SENSITIVE_KEY_RE = re.compile(
    r"^(?:api[_-]?key|apikey|api[_-]?token|token|authorization|x-api-key|password|secret)$",
    re.IGNORECASE,
)


@dataclass(slots=True)
class AdapterResult:
    """Normalized result returned by every provider adapter."""

    provider: str
    url_id: str
    tier: str
    http_status: int | None
    latency_ms: float
    content_bytes: int
    raw_body: str
    mode_used: str
    direct_cost_usd: float | None = None
    error: str | None = None
    reported_credits: float | None = None
    response_headers: dict[str, str] | None = None
    request_spec: dict[str, Any] | None = None


def redact_headers(
    headers: Mapping[str, str] | None,
    secrets: Iterable[str | None] = (),
) -> dict[str, str]:
    """Return a plain dict copy of HTTP headers with any credentials redacted."""
    if not headers:
        return {}
    out: dict[str, str] = {}
    for key, value in headers.items():
        if _SENSITIVE_KEY_RE.match(key):
            out[str(key)] = "[REDACTED]"
        else:
            out[str(key)] = sanitize_error_message(str(value), secrets)
    return out


def redact_params(
    params: Mapping[str, Any] | None,
    secrets: Iterable[str | None] = (),
) -> dict[str, Any]:
    """Return a plain dict copy of request params/payload with credential fields redacted."""
    if not params:
        return {}
    out: dict[str, Any] = {}
    for key, value in params.items():
        if _SENSITIVE_KEY_RE.match(str(key)):
            out[str(key)] = "[REDACTED]"
        elif isinstance(value, Mapping):
            out[str(key)] = redact_params(value, secrets)
        elif isinstance(value, str):
            out[str(key)] = sanitize_error_message(value, secrets)
        else:
            out[str(key)] = value
    return out


def extract_cost_headers(headers: Mapping[str, str] | None) -> dict[str, str]:
    """Extract any response headers whose name matches /credit|cost/i."""
    if not headers:
        return {}
    return {
        str(k): str(v)
        for k, v in headers.items()
        if _COST_HEADER_RE.search(str(k))
    }


def parse_credit_header(raw_value: str | None) -> float | None:
    """Parse an integer/float credit-cost response header safely."""
    if raw_value is None:
        return None
    stripped = raw_value.strip()
    if not stripped:
        return None
    try:
        value = float(stripped)
    except ValueError:
        return None
    if not math.isfinite(value):
        return None
    return value


def sanitize_error_message(message: str, secrets: Iterable[str | None] = ()) -> str:
    """Strip any API keys, tokens, or credentials from an error message."""
    cleaned = message or "unknown_error"
    for secret in secrets:
        if not secret:
            continue
        val = secret.strip()
        if not val:
            continue
        cleaned = cleaned.replace(val, "[REDACTED]")
        url_encoded = urllib.parse.quote(val, safe="")
        if url_encoded:
            cleaned = cleaned.replace(url_encoded, "[REDACTED]")
        b64_colon = base64.b64encode(f"{val}:".encode("utf-8")).decode("ascii")
        cleaned = cleaned.replace(b64_colon, "[REDACTED]")

    cleaned = _QUERY_SECRET_RE.sub(r"\1[REDACTED]", cleaned)
    cleaned = _BEARER_RE.sub(r"\1[REDACTED]", cleaned)
    cleaned = _BASIC_RE.sub(r"\1[REDACTED]", cleaned)
    return cleaned


def format_http_error(
    prefix: str,
    body_text: str | None,
    secrets: Iterable[str | None] = (),
    max_chars: int = 140,
) -> str:
    """Format a non-200 error label with a single-line sanitized snippet (no full HTML)."""
    if not body_text:
        return prefix
    candidate = body_text
    lower = candidate.lower()
    if "<html" in lower or "<!doctype" in lower or "<body" in lower or "<title" in lower:
        stripped_tags = _HTML_TAG_RE.sub(" ", candidate)
        if stripped_tags.strip():
            candidate = stripped_tags
    single_line = " ".join(candidate.split())
    if not single_line:
        return prefix
    redacted = sanitize_error_message(single_line, secrets)
    snippet = redacted[:max_chars].rstrip()
    if not snippet:
        return prefix
    return f"{prefix}: {snippet}"


async def request_with_connect_retry(
    client: httpx.AsyncClient,
    method: str,
    url: str,
    *,
    retry_delays: Sequence[float] | None = None,
    **kwargs: Any,
) -> httpx.Response:
    """Execute an httpx request, retrying only on local httpx.ConnectError (e.g., DNS blips).

    Never retries HTTP responses, timeouts, or ReadError, so zero extra provider
    credits can be consumed by retries.
    """
    delays = CONNECT_RETRY_DELAYS if retry_delays is None else retry_delays
    for attempt in range(len(delays) + 1):
        try:
            return await client.request(method, url, **kwargs)
        except httpx.ConnectError:
            if attempt >= len(delays):
                raise
            delay = delays[attempt]
            if delay > 0:
                await asyncio.sleep(delay)
    raise RuntimeError("Unreachable connect retry state")


class BaseAdapter(ABC):
    """Abstract base class for scraping API adapters."""

    name: str
    timeout_seconds: float = DEFAULT_TIMEOUT_SECONDS

    @abstractmethod
    def required_env_vars(self) -> tuple[str, ...]:
        """Return required environment variable names for live execution."""

    @abstractmethod
    def select_mode(self, tier: str) -> str:
        """Select pricing/execution mode for a given benchmark URL tier."""

    @abstractmethod
    async def fetch(self, client: httpx.AsyncClient, url_entry: dict) -> AdapterResult:
        """Fetch target URL via the provider API and return an AdapterResult."""

    def describe_request(self, url_entry: dict) -> dict[str, Any]:
        """Return a credential-redacted request specification for dry-run and --save-raw."""
        return {
            "method": "GET",
            "url": url_entry.get("url", ""),
            "timeout_seconds": self.timeout_seconds,
        }

    def retry_policy_summary(self) -> dict[str, Any]:
        """Return the base connect-retry policy metadata for diagnostic display."""
        return {
            "max_attempts": len(CONNECT_RETRY_DELAYS) + 1,
            "delays_seconds": list(CONNECT_RETRY_DELAYS),
            "retry_on": "httpx.ConnectError",
        }

    def missing_env_vars(self, env: Mapping[str, str] | None = None) -> list[str]:
        """Return required env var names that are unset or empty."""
        source = os.environ if env is None else env
        return [
            var
            for var in self.required_env_vars()
            if not (source.get(var) or "").strip()
        ]

    def _current_secret_values(self) -> list[str]:
        vals: list[str] = []
        for var in self.required_env_vars():
            raw = (os.environ.get(var) or "").strip()
            if raw:
                vals.append(raw)
        return vals

    def handle_http_exception(
        self,
        exc: Exception,
        url_entry: dict,
        mode_used: str,
        latency_ms: float,
        extra_secrets: Iterable[str | None] = (),
        direct_cost_usd: float | None = None,
        request_spec: dict[str, Any] | None = None,
    ) -> AdapterResult:
        """Convert httpx and runtime errors into a redacted AdapterResult."""
        secrets = [*self._current_secret_values(), *extra_secrets]
        raw_msg = sanitize_error_message(str(exc), secrets)
        http_status: int | None = None

        if isinstance(exc, httpx.TimeoutException):
            err_label = f"timeout:{exc.__class__.__name__}"
        elif isinstance(exc, httpx.ConnectError):
            err_label = f"connect_error:{raw_msg}"
        elif isinstance(exc, httpx.HTTPStatusError):
            http_status = exc.response.status_code
            err_label = f"http_status_error:{http_status}"
        elif isinstance(exc, httpx.HTTPError):
            err_label = f"http_error:{raw_msg}"
        else:
            err_label = f"adapter_error:{raw_msg}"

        return AdapterResult(
            provider=self.name,
            url_id=url_entry["id"],
            tier=url_entry["tier"],
            http_status=http_status,
            latency_ms=round(latency_ms, 2),
            content_bytes=0,
            raw_body="",
            mode_used=mode_used,
            direct_cost_usd=direct_cost_usd,
            error=err_label,
            request_spec=request_spec or self.describe_request(url_entry),
        )
