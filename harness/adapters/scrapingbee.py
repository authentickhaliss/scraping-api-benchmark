"""ScrapingBee HTML API (/api/v1) adapter."""

from __future__ import annotations

import os
import time

import httpx

from harness.adapters.base import (
    AdapterResult,
    BaseAdapter,
    format_http_error,
    parse_credit_header,
)

# ScrapingBee server timeout is 140s; set client timeout to 150s to avoid premature disconnects.
SCRAPINGBEE_TIMEOUT_SECONDS = 150.0


class ScrapingBeeAdapter(BaseAdapter):
    name = "scrapingbee"
    endpoint = "https://app.scrapingbee.com/api/v1"

    def required_env_vars(self) -> tuple[str, ...]:
        return ("SCRAPINGBEE_API_KEY",)

    def select_mode(self, tier: str) -> str:
        if tier == "tier_1_static":
            return "plain_http"
        if tier == "tier_2_js_spa":
            return "js_rendering"
        if tier == "tier_3_ecommerce":
            return "premium_proxy_with_js"
        return "stealth_proxy_with_js"

    def _build_params(self, url: str, tier: str) -> dict[str, str]:
        params: dict[str, str] = {
            "url": url,
        }
        if tier == "tier_1_static":
            params["render_js"] = "false"
        elif tier == "tier_2_js_spa":
            params["render_js"] = "true"
        elif tier == "tier_3_ecommerce":
            params["render_js"] = "true"
            params["premium_proxy"] = "true"
        else:
            params["render_js"] = "true"
            params["stealth_proxy"] = "true"
        return params

    async def fetch(self, client: httpx.AsyncClient, url_entry: dict) -> AdapterResult:
        tier = url_entry["tier"]
        mode_used = self.select_mode(tier)
        api_key = (os.environ.get("SCRAPINGBEE_API_KEY") or "").strip()
        params = self._build_params(url=url_entry["url"], tier=tier)
        headers = {"Authorization": f"Bearer {api_key}"}

        start = time.perf_counter()
        try:
            resp = await client.get(
                self.endpoint,
                params=params,
                headers=headers,
                timeout=SCRAPINGBEE_TIMEOUT_SECONDS,
            )
            elapsed_ms = (time.perf_counter() - start) * 1000.0

            spb_initial = resp.headers.get("Spb-initial-status-code", "").strip()
            if resp.status_code == 200 and spb_initial.isdigit():
                initial_code = int(spb_initial)
                # ScrapingBee follows 3xx redirects automatically; keep 200 when initial hop was 3xx.
                target_status = 200 if 300 <= initial_code < 400 else initial_code
            else:
                target_status = resp.status_code

            raw_body = resp.text if resp.status_code == 200 else ""
            content_bytes = len(resp.content) if resp.status_code == 200 else 0
            reported_credits = parse_credit_header(resp.headers.get("Spb-cost"))
            err_msg = (
                None
                if resp.status_code == 200
                else format_http_error(f"scrapingbee_http_{resp.status_code}", resp.text, (api_key,))
            )

            return AdapterResult(
                provider=self.name,
                url_id=url_entry["id"],
                tier=tier,
                http_status=target_status,
                latency_ms=round(elapsed_ms, 2),
                content_bytes=content_bytes,
                raw_body=raw_body,
                mode_used=mode_used,
                error=err_msg,
                reported_credits=reported_credits,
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
