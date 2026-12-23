"""Oxylabs Web Scraper API (/v1/queries) adapter."""

from __future__ import annotations

import os
import time

import httpx

from harness.adapters.base import AdapterResult, BaseAdapter, DEFAULT_TIMEOUT_SECONDS


class OxylabsAdapter(BaseAdapter):
    name = "oxylabs"
    endpoint = "https://realtime.oxylabs.io/v1/queries"

    def required_env_vars(self) -> tuple[str, ...]:
        return ("OXYLABS_USERNAME", "OXYLABS_PASSWORD")

    def select_mode(self, tier: str) -> str:
        if tier == "tier_1_static":
            return "plain_http"
        if tier == "tier_4_antibot":
            return "stealth_proxy_with_js"
        return "js_rendering"

    async def fetch(self, client: httpx.AsyncClient, url_entry: dict) -> AdapterResult:
        tier = url_entry["tier"]
        mode_used = self.select_mode(tier)
        username = (os.environ.get("OXYLABS_USERNAME") or "").strip()
        password = (os.environ.get("OXYLABS_PASSWORD") or "").strip()

        payload: dict = {
            "source": "universal",
            "url": url_entry["url"],
        }
        if tier != "tier_1_static":
            payload["render"] = "html"

        start = time.perf_counter()
        try:
            resp = await client.post(
                self.endpoint,
                json=payload,
                auth=(username, password),
                timeout=DEFAULT_TIMEOUT_SECONDS,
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
                    error=f"oxylabs_http_{resp.status_code}",
                )

            data = resp.json()
            results = data.get("results") or []
            first = results[0] if results else {}
            target_status = int(first.get("status_code") or 200)
            raw_body = str(first.get("content") or "")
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
                extra_secrets=(username, password),
            )
