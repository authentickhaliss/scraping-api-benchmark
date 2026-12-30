"""ScraperAPI Standard API (api.scraperapi.com) adapter."""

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

# Uniform 180s client timeout (exceeds ScraperAPI's 70s internal retry window
# so client cancellations never trigger premature billing).
SCRAPERAPI_TIMEOUT_SECONDS = 180.0


class ScraperAPIAdapter(BaseAdapter):
    name = "scraperapi"
    endpoint = "https://api.scraperapi.com"
    timeout_seconds = SCRAPERAPI_TIMEOUT_SECONDS

    def required_env_vars(self) -> tuple[str, ...]:
        return ("SCRAPERAPI_API_KEY",)

    def select_mode(self, tier: str) -> str:
        if tier == "tier_1_static":
            return "plain_http"
        if tier == "tier_2_js_spa":
            return "js_rendering"
        # Note: ultra_premium=true is restricted to paid plans and returns 403 on the
        # free tier/trial; premium=true&render=true keeps tier_4_antibot reproducible
        # on the free tier.
        return "premium_proxy_with_js"

    def _build_params(self, api_key: str, url: str, tier: str) -> dict[str, str]:
        params: dict[str, str] = {
            "api_key": api_key,
            "url": url,
        }
        if tier == "tier_2_js_spa":
            params["render"] = "true"
        elif tier in ("tier_3_ecommerce", "tier_4_antibot"):
            # ultra_premium=true is restricted to paid plans and returns 403 on free
            # tier/trial; premium=true&render=true keeps the benchmark reproducible on
            # the free tier across both Tier 3 and Tier 4.
            params["render"] = "true"
            params["premium"] = "true"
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
        api_key = (os.environ.get("SCRAPERAPI_API_KEY") or "").strip()
        params = self._build_params(api_key=api_key, url=url_entry["url"], tier=tier)
        request_spec = self.describe_request(url_entry)

        start = time.perf_counter()
        try:
            resp = await request_with_connect_retry(
                client,
                "GET",
                self.endpoint,
                params=params,
                timeout=SCRAPERAPI_TIMEOUT_SECONDS,
            )
            elapsed_ms = (time.perf_counter() - start) * 1000.0
            resp_headers = redact_headers(resp.headers, (api_key,))

            sa_status = resp.headers.get("Sa-Status-Code", "").strip()
            if resp.status_code == 200 and sa_status.isdigit():
                target_status = int(sa_status)
            else:
                target_status = resp.status_code

            raw_body = resp.text if resp.status_code == 200 else ""
            content_bytes = len(resp.content) if resp.status_code == 200 else 0
            reported_credits = parse_credit_header(resp.headers.get("sa-credit-cost"))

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
                    else format_http_error(f"scraperapi_http_{resp.status_code}", resp.text, (api_key,))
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
