"""Zyte API (/v1/extract) adapter."""

from __future__ import annotations

import base64
import os
import time

import httpx

from harness.adapters.base import (
    AdapterResult,
    BaseAdapter,
    format_http_error,
    request_with_connect_retry,
)

# Zyte browserHtml rendering + anti-bot solving on Tiers 2-4 regularly exceeds 45s.
ZYTE_TIMEOUT_SECONDS = 150.0


class ZyteAdapter(BaseAdapter):
    name = "zyte"
    endpoint = "https://api.zyte.com/v1/extract"

    def required_env_vars(self) -> tuple[str, ...]:
        return ("ZYTE_API_KEY",)

    def select_mode(self, tier: str) -> str:
        if tier == "tier_1_static":
            return "plain_http"
        return "js_rendering"

    async def fetch(self, client: httpx.AsyncClient, url_entry: dict) -> AdapterResult:
        tier = url_entry["tier"]
        mode_used = self.select_mode(tier)
        api_key = (os.environ.get("ZYTE_API_KEY") or "").strip()

        if tier == "tier_1_static":
            payload: dict = {"url": url_entry["url"], "httpResponseBody": True}
        else:
            payload = {"url": url_entry["url"], "browserHtml": True}

        start = time.perf_counter()
        try:
            resp = await request_with_connect_retry(
                client,
                "POST",
                self.endpoint,
                json=payload,
                auth=(api_key, ""),
                timeout=ZYTE_TIMEOUT_SECONDS,
            )
            elapsed_ms = (time.perf_counter() - start) * 1000.0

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
                    error=format_http_error(f"zyte_http_{resp.status_code}", resp.text, (api_key,)),
                )

            data = resp.json()
            target_status = int(data.get("statusCode") or 200)
            raw_body = ""
            if data.get("browserHtml"):
                raw_body = str(data["browserHtml"])
            elif data.get("httpResponseBody"):
                decoded = base64.b64decode(data["httpResponseBody"])
                raw_body = decoded.decode("utf-8", errors="replace")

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
            )
        except Exception as exc:
            elapsed_ms = (time.perf_counter() - start) * 1000.0
            return self.handle_http_exception(
                exc,
                url_entry=url_entry,
                mode_used=mode_used,
                latency_ms=elapsed_ms,
                extra_secrets=(api_key,),
            )
