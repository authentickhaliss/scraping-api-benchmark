"""Bright Data Web Unlocker API adapter."""

from __future__ import annotations

import os
import time

import httpx

from harness.adapters.base import AdapterResult, BaseAdapter, DEFAULT_TIMEOUT_SECONDS


class BrightDataAdapter(BaseAdapter):
    name = "brightdata"
    endpoint = "https://api.brightdata.com/request"

    def required_env_vars(self) -> tuple[str, ...]:
        return ("BRIGHTDATA_API_KEY", "BRIGHTDATA_ZONE")

    def select_mode(self, tier: str) -> str:
        return "stealth_proxy_with_js"

    async def fetch(self, client: httpx.AsyncClient, url_entry: dict) -> AdapterResult:
        tier = url_entry["tier"]
        mode_used = self.select_mode(tier)
        api_key = (os.environ.get("BRIGHTDATA_API_KEY") or "").strip()
        zone = (os.environ.get("BRIGHTDATA_ZONE") or "").strip()

        payload = {
            "zone": zone,
            "url": url_entry["url"],
            "format": "raw",
        }
        headers = {
            "Authorization": f"Bearer {api_key}",
            "Content-Type": "application/json",
        }

        start = time.perf_counter()
        try:
            resp = await client.post(
                self.endpoint,
                json=payload,
                headers=headers,
                timeout=DEFAULT_TIMEOUT_SECONDS,
            )
            elapsed_ms = (time.perf_counter() - start) * 1000.0
            raw_body = resp.text if resp.status_code == 200 else ""
            content_bytes = len(resp.content) if resp.status_code == 200 else 0

            return AdapterResult(
                provider=self.name,
                url_id=url_entry["id"],
                tier=tier,
                http_status=resp.status_code,
                latency_ms=round(elapsed_ms, 2),
                content_bytes=content_bytes,
                raw_body=raw_body,
                mode_used=mode_used,
                error=None if resp.status_code == 200 else f"brightdata_http_{resp.status_code}",
            )
        except Exception as exc:
            elapsed_ms = (time.perf_counter() - start) * 1000.0
            return self.handle_http_exception(
                exc,
                url_entry=url_entry,
                mode_used=mode_used,
                latency_ms=elapsed_ms,
                extra_secrets=(api_key, zone),
            )
