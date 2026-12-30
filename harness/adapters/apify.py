"""Apify website-content-crawler Actor adapter."""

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

# Apify allows waitForFinish up to 60s per call; allow 3 wait calls (180s total
# Actor wall budget) to match the uniform 180s HTTP timeout across all adapters.
APIFY_WAIT_TIMEOUT_SECONDS = 75.0
APIFY_MAX_WAIT_CALLS = 3
APIFY_ABORT_TIMEOUT_SECONDS = 10.0


class ApifyAdapter(BaseAdapter):
    name = "apify"
    timeout_seconds = DEFAULT_TIMEOUT_SECONDS
    runs_endpoint = (
        "https://api.apify.com/v2/acts/apify~website-content-crawler/runs?waitForFinish=60"
    )
    actor_runs_base = "https://api.apify.com/v2/actor-runs"
    datasets_base = "https://api.apify.com/v2/datasets"

    def required_env_vars(self) -> tuple[str, ...]:
        return ("APIFY_API_TOKEN",)

    def select_mode(self, tier: str) -> str:
        if tier == "tier_1_static":
            return "plain_http"
        if tier == "tier_2_js_spa":
            return "js_rendering"
        return "stealth_proxy_with_js"

    def _crawler_type_for_tier(self, tier: str) -> str:
        if tier == "tier_1_static":
            return "cheerio"
        # Use explicit Playwright on T2–T4 so JS/SPAs are always rendered rather
        # than relying on playwright:adaptive heuristics.
        return "playwright:firefox"

    def _build_actor_input(self, url: str, tier: str) -> dict:
        # htmlTransformer="none" + removeElementsCssSelector="" disables Readability
        # boilerplate stripping so Apify returns untransformed HTML matching the
        # raw-DOM baseline evaluated across all 6 adapters.
        actor_input: dict = {
            "startUrls": [{"url": url}],
            "maxCrawlPages": 1,
            "maxCrawlDepth": 0,
            "crawlerType": self._crawler_type_for_tier(tier),
            "htmlTransformer": "none",
            "removeElementsCssSelector": "",
            "saveHtml": True,
            "saveMarkdown": False,
        }
        if tier in ("tier_3_ecommerce", "tier_4_antibot"):
            actor_input["proxyConfiguration"] = {"useApifyProxy": True}
        return actor_input

    def describe_request(self, url_entry: dict) -> dict:
        return {
            "method": "POST",
            "url": self.runs_endpoint,
            "headers": {
                "Authorization": "[REDACTED]",
                "Content-Type": "application/json",
            },
            "json": self._build_actor_input(url_entry["url"], url_entry["tier"]),
            "timeout_seconds": self.timeout_seconds,
            "poll_timeout_seconds": APIFY_WAIT_TIMEOUT_SECONDS,
            "abort_timeout_seconds": APIFY_ABORT_TIMEOUT_SECONDS,
        }

    async def fetch(self, client: httpx.AsyncClient, url_entry: dict) -> AdapterResult:
        tier = url_entry["tier"]
        mode_used = self.select_mode(tier)
        api_token = (os.environ.get("APIFY_API_TOKEN") or "").strip()
        actor_input = self._build_actor_input(url_entry["url"], tier)
        request_spec = self.describe_request(url_entry)

        headers = {
            "Authorization": f"Bearer {api_token}",
            "Content-Type": "application/json",
        }

        start = time.perf_counter()
        direct_cost_usd: float | None = None
        try:
            run_resp = await request_with_connect_retry(
                client,
                "POST",
                self.runs_endpoint,
                json=actor_input,
                headers=headers,
                timeout=APIFY_WAIT_TIMEOUT_SECONDS,
            )
            run_headers = redact_headers(run_resp.headers, (api_token,))
            if run_resp.status_code not in (200, 201):
                elapsed_ms = (time.perf_counter() - start) * 1000.0
                return AdapterResult(
                    provider=self.name,
                    url_id=url_entry["id"],
                    tier=tier,
                    http_status=run_resp.status_code,
                    latency_ms=round(elapsed_ms, 2),
                    content_bytes=0,
                    raw_body="",
                    mode_used=mode_used,
                    error=format_http_error(
                        f"apify_http_{run_resp.status_code}",
                        run_resp.text,
                        (api_token,),
                    ),
                    response_headers=run_headers,
                    request_spec=request_spec,
                )

            run_data = (run_resp.json().get("data") or {})
            if run_data.get("usageTotalUsd") is not None:
                direct_cost_usd = float(run_data["usageTotalUsd"])

            run_id = run_data.get("id")
            run_status = run_data.get("status")
            dataset_id = run_data.get("defaultDatasetId")
            last_headers = run_headers

            wait_calls = 1
            while run_status in ("RUNNING", "READY") and run_id and wait_calls < APIFY_MAX_WAIT_CALLS:
                wait_calls += 1
                poll_url = f"{self.actor_runs_base}/{run_id}?waitForFinish=60"
                poll_resp = await request_with_connect_retry(
                    client,
                    "GET",
                    poll_url,
                    headers={"Authorization": f"Bearer {api_token}"},
                    timeout=APIFY_WAIT_TIMEOUT_SECONDS,
                )
                last_headers = redact_headers(poll_resp.headers, (api_token,))
                if poll_resp.status_code != 200:
                    elapsed_ms = (time.perf_counter() - start) * 1000.0
                    return AdapterResult(
                        provider=self.name,
                        url_id=url_entry["id"],
                        tier=tier,
                        http_status=poll_resp.status_code,
                        latency_ms=round(elapsed_ms, 2),
                        content_bytes=0,
                        raw_body="",
                        mode_used=mode_used,
                        direct_cost_usd=direct_cost_usd,
                        error=format_http_error(
                            f"apify_poll_http_{poll_resp.status_code}",
                            poll_resp.text,
                            (api_token,),
                        ),
                        response_headers=last_headers,
                        request_spec=request_spec,
                    )
                run_data = (poll_resp.json().get("data") or {})
                if run_data.get("usageTotalUsd") is not None:
                    direct_cost_usd = float(run_data["usageTotalUsd"])
                run_status = run_data.get("status")
                dataset_id = run_data.get("defaultDatasetId") or dataset_id

            if run_status in ("RUNNING", "READY") and run_id:
                abort_url = f"{self.actor_runs_base}/{run_id}/abort"
                try:
                    await client.post(
                        abort_url,
                        headers={"Authorization": f"Bearer {api_token}"},
                        timeout=APIFY_ABORT_TIMEOUT_SECONDS,
                    )
                except Exception:
                    pass

            if run_status != "SUCCEEDED" or not dataset_id:
                elapsed_ms = (time.perf_counter() - start) * 1000.0
                return AdapterResult(
                    provider=self.name,
                    url_id=url_entry["id"],
                    tier=tier,
                    http_status=None,
                    latency_ms=round(elapsed_ms, 2),
                    content_bytes=0,
                    raw_body="",
                    mode_used=mode_used,
                    direct_cost_usd=direct_cost_usd,
                    error=f"apify_run_status:{run_status}",
                    response_headers=last_headers,
                    request_spec=request_spec,
                )

            items_url = f"{self.datasets_base}/{dataset_id}/items"
            items_resp = await request_with_connect_retry(
                client,
                "GET",
                items_url,
                params={"clean": "true", "limit": "1"},
                headers=headers,
                timeout=DEFAULT_TIMEOUT_SECONDS,
            )
            elapsed_ms = (time.perf_counter() - start) * 1000.0
            items_headers = redact_headers(items_resp.headers, (api_token,))

            if items_resp.status_code != 200:
                return AdapterResult(
                    provider=self.name,
                    url_id=url_entry["id"],
                    tier=tier,
                    http_status=items_resp.status_code,
                    latency_ms=round(elapsed_ms, 2),
                    content_bytes=0,
                    raw_body="",
                    mode_used=mode_used,
                    direct_cost_usd=direct_cost_usd,
                    error=format_http_error(
                        f"apify_dataset_http_{items_resp.status_code}",
                        items_resp.text,
                        (api_token,),
                    ),
                    response_headers=items_headers,
                    request_spec=request_spec,
                )

            items = items_resp.json()
            if not isinstance(items, list) or not items:
                return AdapterResult(
                    provider=self.name,
                    url_id=url_entry["id"],
                    tier=tier,
                    http_status=None,
                    latency_ms=round(elapsed_ms, 2),
                    content_bytes=0,
                    raw_body="",
                    mode_used=mode_used,
                    direct_cost_usd=direct_cost_usd,
                    error="apify_empty_dataset",
                    response_headers=items_headers,
                    request_spec=request_spec,
                )

            first = items[0] or {}
            crawl_info = first.get("crawl") or {}
            target_status = int(crawl_info.get("httpStatusCode") or 200)
            raw_body = first.get("html") or first.get("text") or ""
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
                direct_cost_usd=direct_cost_usd,
                error=None,
                response_headers=items_headers,
                request_spec=request_spec,
            )
        except Exception as exc:
            elapsed_ms = (time.perf_counter() - start) * 1000.0
            return self.handle_http_exception(
                exc,
                url_entry=url_entry,
                mode_used=mode_used,
                latency_ms=elapsed_ms,
                extra_secrets=(api_token,),
                direct_cost_usd=direct_cost_usd,
                request_spec=request_spec,
            )
