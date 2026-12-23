"""Offline unit tests for harness.pricing driven by harness/pricing_rules.json."""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from harness.pricing import aggregate_provider_metrics, calculate_attempt_cost

PRICING_RULES_PATH = (
    Path(__file__).resolve().parents[1] / "harness" / "pricing_rules.json"
)


@pytest.fixture(scope="module")
def pricing_rules() -> dict:
    with PRICING_RULES_PATH.open("r", encoding="utf-8") as fh:
        return json.load(fh)


def test_firecrawl_403_unbilled_vs_404_billed_and_stealth_multiplier(
    pricing_rules: dict,
) -> None:
    unbilled_403 = calculate_attempt_cost(
        provider="firecrawl",
        mode="stealth_proxy_with_js",
        http_status=403,
        clean=False,
        pricing_rules=pricing_rules,
    )
    assert unbilled_403["billed"] is False
    assert unbilled_403["credits_charged"] == 0.0
    assert unbilled_403["cost_usd"] == 0.0

    billed_404 = calculate_attempt_cost(
        provider="firecrawl",
        mode="plain_http",
        http_status=404,
        clean=False,
        pricing_rules=pricing_rules,
    )
    assert billed_404["billed"] is True
    assert billed_404["credits_charged"] == 1.0
    assert billed_404["cost_usd"] == pytest.approx(0.0038)

    stealth_200 = calculate_attempt_cost(
        provider="firecrawl",
        mode="stealth_proxy_with_js",
        http_status=200,
        clean=True,
        pricing_rules=pricing_rules,
    )
    assert stealth_200["billed"] is True
    assert stealth_200["credits_charged"] == 5.0
    assert stealth_200["cost_usd"] == pytest.approx(0.019)


def test_scrapingbee_75x_stealth_multiplier_and_404_billed(
    pricing_rules: dict,
) -> None:
    stealth = calculate_attempt_cost(
        provider="scrapingbee",
        mode="stealth_proxy_with_js",
        http_status=200,
        clean=True,
        pricing_rules=pricing_rules,
    )
    assert stealth["billed"] is True
    assert stealth["credits_charged"] == 75.0
    assert stealth["cost_usd"] == pytest.approx(75.0 * 0.2533 / 1000.0)

    not_found = calculate_attempt_cost(
        provider="scrapingbee",
        mode="plain_http",
        http_status=404,
        clean=False,
        pricing_rules=pricing_rules,
    )
    assert not_found["billed"] is True
    assert not_found["credits_charged"] == 1.0
    assert not_found["cost_usd"] == pytest.approx(0.2533 / 1000.0)


def test_unknown_mode_falls_back_to_plain_http(pricing_rules: dict) -> None:
    fallback = calculate_attempt_cost(
        provider="scrapingbee",
        mode="unrecognized_mode_name",
        http_status=200,
        clean=True,
        pricing_rules=pricing_rules,
    )
    assert fallback["billed"] is True
    assert fallback["credits_charged"] == 1.0
    assert fallback["cost_usd"] == pytest.approx(0.2533 / 1000.0)


def test_brightdata_flat_rate_and_404_unbilled(pricing_rules: dict) -> None:
    ok_200 = calculate_attempt_cost(
        provider="brightdata",
        mode="stealth_proxy_with_js",
        http_status=200,
        clean=True,
        pricing_rules=pricing_rules,
    )
    assert ok_200["billed"] is True
    assert ok_200["cost_usd"] == pytest.approx(0.0015)

    not_found = calculate_attempt_cost(
        provider="brightdata",
        mode="stealth_proxy_with_js",
        http_status=404,
        clean=False,
        pricing_rules=pricing_rules,
    )
    assert not_found["billed"] is False
    assert not_found["cost_usd"] == 0.0


def test_zyte_tiered_browser_and_http_rates(pricing_rules: dict) -> None:
    tier1_http = calculate_attempt_cost(
        provider="zyte",
        mode="plain_http",
        http_status=200,
        clean=True,
        pricing_rules=pricing_rules,
        tier="tier_1_static",
    )
    assert tier1_http["billed"] is True
    assert tier1_http["credits_charged"] is None
    assert tier1_http["cost_usd"] == pytest.approx(0.13 / 1000.0)

    tier4_browser = calculate_attempt_cost(
        provider="zyte",
        mode="js_rendering",
        http_status=200,
        clean=True,
        pricing_rules=pricing_rules,
        tier="tier_4_antibot",
    )
    assert tier4_browser["billed"] is True
    assert tier4_browser["cost_usd"] == pytest.approx(16.08 / 1000.0)

    tier4_blocked_403 = calculate_attempt_cost(
        provider="zyte",
        mode="js_rendering",
        http_status=403,
        clean=False,
        pricing_rules=pricing_rules,
        tier="tier_4_antibot",
    )
    assert tier4_blocked_403["billed"] is False
    assert tier4_blocked_403["cost_usd"] == 0.0


def test_apify_direct_usage_total_usd(pricing_rules: dict) -> None:
    apify_cost = calculate_attempt_cost(
        provider="apify",
        mode="stealth_proxy_with_js",
        http_status=403,
        clean=False,
        pricing_rules=pricing_rules,
        direct_cost_usd=0.0064,
    )
    assert apify_cost["billed"] is True
    assert apify_cost["credits_charged"] is None
    assert apify_cost["cost_usd"] == pytest.approx(0.0064)


def test_aggregate_provider_metrics_and_zero_clean_handling() -> None:
    runs = [
        {
            "provider": "firecrawl",
            "status": "clean",
            "clean": True,
            "latency_ms": 1000.0,
            "cost_usd": 0.019,
        },
        {
            "provider": "firecrawl",
            "status": "clean",
            "clean": True,
            "latency_ms": 2000.0,
            "cost_usd": 0.019,
        },
        {
            "provider": "firecrawl",
            "status": "soft_block",
            "clean": False,
            "latency_ms": 3000.0,
            "cost_usd": 0.019,
        },
        {
            "provider": "firecrawl",
            "status": "hard_error",
            "clean": False,
            "latency_ms": 4000.0,
            "cost_usd": 0.0,
        },
    ]
    summary = aggregate_provider_metrics("firecrawl", runs)

    assert summary["total_attempts"] == 4
    assert summary["clean_count"] == 2
    assert summary["soft_block_count"] == 1
    assert summary["hard_error_count"] == 1
    assert summary["total_cost_usd"] == pytest.approx(0.057)
    # 0.057 USD total across 2 clean pages => 28.5 USD per 1,000 clean pages.
    assert summary["effective_cost_per_1k_clean_usd"] == pytest.approx(28.5)
    assert summary["p50_latency_ms"] == pytest.approx(2500.0)
    assert summary["p95_latency_ms"] == pytest.approx(3850.0)

    zero_clean_runs = [
        {
            "provider": "firecrawl",
            "status": "soft_block",
            "clean": False,
            "latency_ms": 1500.0,
            "cost_usd": 0.019,
        }
    ]
    zero_summary = aggregate_provider_metrics("firecrawl", zero_clean_runs)
    assert zero_summary["clean_count"] == 0
    assert zero_summary["effective_cost_per_1k_clean_usd"] is None
