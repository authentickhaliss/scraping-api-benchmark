"""ZenRows Fetch API (/v1/) adapter."""

from __future__ import annotations

import os
import time

import httpx

from harness.adapters.base import (
    AdapterResult,
    BaseAdapter,
    format_http_error,
    parse_credit_header,
    redact_headers,
    redact_params,
    request_with_connect_retry,
)

# ZenRows docs recommend >=180s client timeout to avoid HTTP 499 (CTX0001) disconnects.
ZENROWS_TIMEOUT_SECONDS = 180.0


class ZenRowsAdapter(BaseAdapter):
    name = "zenrows"
    endpoint = "https://api.zenrows.com/v1/"
    timeout_seconds = ZENROWS_TIMEOUT_SECONDS

    def required_env_vars(self) -> tuple[str, ...]:
        return ("ZENROWS_API_KEY",)

    def select_mode(self, tier: str) -> str:
        if tier == "tier_1_static":
            return "plain_http"
        if tier == "tier_2_js_spa":
            return "js_rendering"
        # ZenRows has no separate stealth proxy parameter; both tier_3_ecommerce and
        # tier_4_antibot use js_render=true + premium_proxy=true (25x credits).
        return "premium_proxy_with_js"

    def _build_params(self, api_key: str, url: str, tier: str) -> dict[str, str]:
        params: dict[str, str] = {
            "apikey": api_key,
            "url": url,
        }
        if tier == "tier_2_js_spa":
            params["js_render"] = "true"
        elif tier in ("tier_3_ecommerce", "tier_4_antibot"):
            params["js_render"] = "true"
            params["premium_proxy"] = "true"
        return params

    def describe_request(self, url_entry: dict) -> dict:
        params = self._build_params(
            api_key="[REDACTED]",
            url=url_entry["url"],
            tier=url_entry["tier"],
        )
        return {
            "method": "GET",
            "url": self.endpoint,
            "params": redact_params(params),
            "timeout_seconds": self.timeout_seconds,
        }

    async def fetch(self, client: httpx.AsyncClient, url_entry: dict) -> AdapterResult:
        tier = url_entry["tier"]
        mode_used = self.select_mode(tier)
        api_key = (os.environ.get("ZENROWS_API_KEY") or "").strip()
        params = self._build_params(api_key=api_key, url=url_entry["url"], tier=tier)
        request_spec = self.describe_request(url_entry)

        start = time.perf_counter()
        try:
            resp = await request_with_connect_retry(
                client,
                "GET",
                self.endpoint,
                params=params,
                timeout=ZENROWS_TIMEOUT_SECONDS,
            )
            elapsed_ms = (time.perf_counter() - start) * 1000.0
            resp_headers = redact_headers(resp.headers, (api_key,))

            zr_status = resp.headers.get("Zr-Final-Status", "").strip()
            if resp.status_code == 200 and zr_status.isdigit():
                target_status = int(zr_status)
            else:
                target_status = resp.status_code

            raw_body = resp.text if resp.status_code == 200 else ""
            content_bytes = len(resp.content) if resp.status_code == 200 else 0
            reported_credits = parse_credit_header(resp.headers.get("X-Request-Credits"))

            return AdapterResult(
                provider=self.name,
                url_id=url_entry["id"],
                tier=tier,
                http_status=target_status,
                latency_ms=round(elapsed_ms, 2),
                content_bytes=content_bytes,
                raw_body=raw_body,
                mode_used=mode_used,
                error=(
                    None
                    if resp.status_code == 200
                    else format_http_error(f"zenrows_http_{resp.status_code}", resp.text, (api_key,))
                ),
                reported_credits=reported_credits,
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
