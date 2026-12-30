"""Firecrawl Scrape API (/v2/scrape) adapter."""

from __future__ import annotations

import os
import time

import httpx

from harness.adapters.base import (
    AdapterResult,
    BaseAdapter,
    DEFAULT_TIMEOUT_SECONDS,
    format_http_error,
    redact_headers,
    request_with_connect_retry,
)


class FirecrawlAdapter(BaseAdapter):
    name = "firecrawl"
    endpoint = "https://api.firecrawl.dev/v2/scrape"
    timeout_seconds = DEFAULT_TIMEOUT_SECONDS

    def required_env_vars(self) -> tuple[str, ...]:
        return ("FIRECRAWL_API_KEY",)

    def select_mode(self, tier: str) -> str:
        if tier == "tier_1_static":
            return "plain_http"
        if tier == "tier_2_js_spa":
            return "js_rendering"
        return "stealth_proxy_with_js"

    def _build_payload(self, url: str) -> dict:
        # maxAge=0 disables Firecrawl v2's default 2-day cache so benchmark latency
        # and anti-bot measurements reflect live fetches. Request rawHtml (unstripped
        # post-render DOM) for format parity with all other adapters, and omit
        # deprecated "proxy" so Firecrawl uses its default "auto" escalation (1 credit).
        return {
            "url": url,
            "formats": ["rawHtml"],
            "maxAge": 0,
        }

    def describe_request(self, url_entry: dict) -> dict:
        return {
            "method": "POST",
            "url": self.endpoint,
            "headers": {
                "Authorization": "[REDACTED]",
                "Content-Type": "application/json",
            },
            "json": self._build_payload(url_entry["url"]),
            "timeout_seconds": self.timeout_seconds,
        }

    async def fetch(self, client: httpx.AsyncClient, url_entry: dict) -> AdapterResult:
        tier = url_entry["tier"]
        mode_used = self.select_mode(tier)
        api_key = (os.environ.get("FIRECRAWL_API_KEY") or "").strip()
        payload = self._build_payload(url_entry["url"])
        request_spec = self.describe_request(url_entry)

        headers = {
            "Authorization": f"Bearer {api_key}",
            "Content-Type": "application/json",
        }

        start = time.perf_counter()
        try:
            resp = await request_with_connect_retry(
                client,
                "POST",
                self.endpoint,
                json=payload,
                headers=headers,
                timeout=DEFAULT_TIMEOUT_SECONDS,
            )
            elapsed_ms = (time.perf_counter() - start) * 1000.0
            resp_headers = redact_headers(resp.headers, (api_key,))

            if resp.status_code != 200:
                return AdapterResult(
                    provider=self.name,
                    url_id=url_entry["id"],
                    tier=tier,
                    http_status=resp.status_code,
                    latency_ms=round(elapsed_ms, 2),
                    content_bytes=0,
                    raw_body="",
                    mode_used=mode_used,
                    error=format_http_error(
                        f"firecrawl_http_{resp.status_code}",
                        resp.text,
                        (api_key,),
                    ),
                    response_headers=resp_headers,
                    request_spec=request_spec,
                )

            body_json = resp.json()
            if not body_json.get("success"):
                api_err = body_json.get("error") or "unsuccessful"
                return AdapterResult(
                    provider=self.name,
                    url_id=url_entry["id"],
                    tier=tier,
                    http_status=resp.status_code,
                    latency_ms=round(elapsed_ms, 2),
                    content_bytes=0,
                    raw_body="",
                    mode_used=mode_used,
                    error=format_http_error(
                        f"firecrawl_http_{resp.status_code}",
                        str(api_err),
                        (api_key,),
                    ),
                    response_headers=resp_headers,
                    request_spec=request_spec,
                )

            data = body_json.get("data") or {}
            metadata = data.get("metadata") or {}
            raw_target_status = metadata.get("statusCode")
            target_status = (
                int(raw_target_status) if raw_target_status is not None else 200
            )
            raw_body = data.get("rawHtml") or data.get("html") or ""
            content_bytes = len(raw_body.encode("utf-8", errors="replace"))

            return AdapterResult(
                provider=self.name,
                url_id=url_entry["id"],
                tier=tier,
                http_status=target_status,
                latency_ms=round(elapsed_ms, 2),
                content_bytes=content_bytes,
                raw_body=raw_body,
                mode_used=mode_used,
                error=None,
                response_headers=resp_headers,
                request_spec=request_spec,
            )
        except Exception as exc:
            elapsed_ms = (time.perf_counter() - start) * 1000.0
            return self.handle_http_exception(
                exc,
                url_entry=url_entry,
                mode_used=mode_used,
                latency_ms=elapsed_ms,
                extra_secrets=(api_key,),
                request_spec=request_spec,
            )
