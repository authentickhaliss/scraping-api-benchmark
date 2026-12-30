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


def test_firecrawl_billing_and_flat_enhanced_proxy_rate(
    pricing_rules: dict,
) -> None:
    expected_single_credit_usd = 1.2667 / 1000.0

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
    assert billed_404["cost_usd"] == pytest.approx(expected_single_credit_usd)

    billed_500 = calculate_attempt_cost(
        provider="firecrawl",
        mode="plain_http",
        http_status=500,
        clean=False,
        pricing_rules=pricing_rules,
    )
    assert billed_500["billed"] is True
    assert billed_500["credits_charged"] == 1.0
    assert billed_500["cost_usd"] == pytest.approx(expected_single_credit_usd)

    unbilled_timeout = calculate_attempt_cost(
        provider="firecrawl",
        mode="plain_http",
        http_status=None,
        clean=False,
        pricing_rules=pricing_rules,
    )
    assert unbilled_timeout["billed"] is False
    assert unbilled_timeout["credits_charged"] == 0.0
    assert unbilled_timeout["cost_usd"] == 0.0

    stealth_200 = calculate_attempt_cost(
        provider="firecrawl",
        mode="stealth_proxy_with_js",
        http_status=200,
        clean=True,
        pricing_rules=pricing_rules,
    )
    assert stealth_200["billed"] is True
    assert stealth_200["credits_charged"] == 1.0
    assert stealth_200["cost_usd"] == pytest.approx(expected_single_credit_usd)

    premium_200 = calculate_attempt_cost(
        provider="firecrawl",
        mode="premium_proxy_with_js",
        http_status=200,
        clean=True,
        pricing_rules=pricing_rules,
    )
    assert premium_200["billed"] is True
    assert premium_200["credits_charged"] == 1.0
    assert premium_200["cost_usd"] == pytest.approx(expected_single_credit_usd)


def test_scrapedo_25x_super_render_multiplier_and_404_410_billed(
    pricing_rules: dict,
) -> None:
    super_render = calculate_attempt_cost(
        provider="scrapedo",
        mode="premium_proxy_with_js",
        http_status=200,
        clean=True,
        pricing_rules=pricing_rules,
    )
    assert super_render["billed"] is True
    assert super_render["credits_charged"] == 25.0
    assert super_render["cost_usd"] == pytest.approx(25.0 * 0.116 / 1000.0)

    js_only = calculate_attempt_cost(
        provider="scrapedo",
        mode="js_rendering",
        http_status=200,
        clean=True,
        pricing_rules=pricing_rules,
    )
    assert js_only["billed"] is True
    assert js_only["credits_charged"] == 5.0
    assert js_only["cost_usd"] == pytest.approx(5.0 * 0.116 / 1000.0)

    not_found = calculate_attempt_cost(
        provider="scrapedo",
        mode="plain_http",
        http_status=404,
        clean=False,
        pricing_rules=pricing_rules,
    )
    assert not_found["billed"] is True
    assert not_found["credits_charged"] == 1.0
    assert not_found["cost_usd"] == pytest.approx(0.116 / 1000.0)

    gone_410 = calculate_attempt_cost(
        provider="scrapedo",
        mode="plain_http",
        http_status=410,
        clean=False,
        pricing_rules=pricing_rules,
    )
    assert gone_410["billed"] is True
    assert gone_410["credits_charged"] == 1.0
    assert gone_410["cost_usd"] == pytest.approx(0.116 / 1000.0)

    blocked_403 = calculate_attempt_cost(
        provider="scrapedo",
        mode="plain_http",
        http_status=403,
        clean=False,
        pricing_rules=pricing_rules,
    )
    assert blocked_403["billed"] is False
    assert blocked_403["cost_usd"] == 0.0

    server_err_500 = calculate_attempt_cost(
        provider="scrapedo",
        mode="plain_http",
        http_status=500,
        clean=False,
        pricing_rules=pricing_rules,
    )
    assert server_err_500["billed"] is False
    assert server_err_500["cost_usd"] == 0.0


def test_zenrows_25x_protected_multiplier_404_billed_and_403_unbilled(
    pricing_rules: dict,
) -> None:
    protected_200 = calculate_attempt_cost(
        provider="zenrows",
        mode="premium_proxy_with_js",
        http_status=200,
        clean=True,
        pricing_rules=pricing_rules,
    )
    assert protected_200["billed"] is True
    assert protected_200["credits_charged"] == 25.0
    assert protected_200["cost_usd"] == pytest.approx(25.0 * 0.4222 / 1000.0)

    billed_404 = calculate_attempt_cost(
        provider="zenrows",
        mode="plain_http",
        http_status=404,
        clean=False,
        pricing_rules=pricing_rules,
    )
    assert billed_404["billed"] is True
    assert billed_404["credits_charged"] == 1.0
    assert billed_404["cost_usd"] == pytest.approx(0.4222 / 1000.0)

    unbilled_403 = calculate_attempt_cost(
        provider="zenrows",
        mode="stealth_proxy_with_js",
        http_status=403,
        clean=False,
        pricing_rules=pricing_rules,
    )
    assert unbilled_403["billed"] is False
    assert unbilled_403["credits_charged"] == 0.0
    assert unbilled_403["cost_usd"] == 0.0

    billed_410 = calculate_attempt_cost(
        provider="zenrows",
        mode="plain_http",
        http_status=410,
        clean=False,
        pricing_rules=pricing_rules,
    )
    assert billed_410["billed"] is True
    assert billed_410["credits_charged"] == 1.0
    assert billed_410["cost_usd"] == pytest.approx(0.4222 / 1000.0)

    unbilled_500 = calculate_attempt_cost(
        provider="zenrows",
        mode="plain_http",
        http_status=500,
        clean=False,
        pricing_rules=pricing_rules,
    )
    assert unbilled_500["billed"] is False
    assert unbilled_500["cost_usd"] == 0.0

    unbilled_timeout = calculate_attempt_cost(
        provider="zenrows",
        mode="plain_http",
        http_status=None,
        clean=False,
        pricing_rules=pricing_rules,
    )
    assert unbilled_timeout["billed"] is False
    assert unbilled_timeout["cost_usd"] == 0.0


def test_unknown_mode_falls_back_to_plain_http(pricing_rules: dict) -> None:
    fallback = calculate_attempt_cost(
        provider="scrapedo",
        mode="unrecognized_mode_name",
        http_status=200,
        clean=True,
        pricing_rules=pricing_rules,
    )
    assert fallback["billed"] is True
    assert fallback["credits_charged"] == 1.0
    assert fallback["cost_usd"] == pytest.approx(0.116 / 1000.0)


def test_scraperapi_multipliers_404_billed_and_403_500_unbilled(
    pricing_rules: dict,
) -> None:
    js_200 = calculate_attempt_cost(
        provider="scraperapi",
        mode="js_rendering",
        http_status=200,
        clean=True,
        pricing_rules=pricing_rules,
    )
    assert js_200["billed"] is True
    assert js_200["credits_charged"] == 10.0
    assert js_200["cost_usd"] == pytest.approx(10.0 * 0.49 / 1000.0)

    premium_js_200 = calculate_attempt_cost(
        provider="scraperapi",
        mode="premium_proxy_with_js",
        http_status=200,
        clean=True,
        pricing_rules=pricing_rules,
    )
    assert premium_js_200["billed"] is True
    assert premium_js_200["credits_charged"] == 25.0
    assert premium_js_200["cost_usd"] == pytest.approx(25.0 * 0.49 / 1000.0)

    stealth_no_js_200 = calculate_attempt_cost(
        provider="scraperapi",
        mode="stealth_proxy_no_js",
        http_status=200,
        clean=True,
        pricing_rules=pricing_rules,
    )
    assert stealth_no_js_200["billed"] is True
    assert stealth_no_js_200["credits_charged"] == 30.0
    assert stealth_no_js_200["cost_usd"] == pytest.approx(30.0 * 0.49 / 1000.0)

    stealth_js_200 = calculate_attempt_cost(
        provider="scraperapi",
        mode="stealth_proxy_with_js",
        http_status=200,
        clean=True,
        pricing_rules=pricing_rules,
    )
    assert stealth_js_200["billed"] is True
    assert stealth_js_200["credits_charged"] == 75.0
    assert stealth_js_200["cost_usd"] == pytest.approx(75.0 * 0.49 / 1000.0)

    not_found_404 = calculate_attempt_cost(
        provider="scraperapi",
        mode="plain_http",
        http_status=404,
        clean=False,
        pricing_rules=pricing_rules,
    )
    assert not_found_404["billed"] is True
    assert not_found_404["credits_charged"] == 1.0
    assert not_found_404["cost_usd"] == pytest.approx(0.49 / 1000.0)

    gone_410 = calculate_attempt_cost(
        provider="scraperapi",
        mode="plain_http",
        http_status=410,
        clean=False,
        pricing_rules=pricing_rules,
    )
    assert gone_410["billed"] is False
    assert gone_410["credits_charged"] == 0.0
    assert gone_410["cost_usd"] == 0.0

    blocked_403 = calculate_attempt_cost(
        provider="scraperapi",
        mode="premium_proxy_with_js",
        http_status=403,
        clean=False,
        pricing_rules=pricing_rules,
    )
    assert blocked_403["billed"] is False
    assert blocked_403["credits_charged"] == 0.0
    assert blocked_403["cost_usd"] == 0.0

    server_err_500 = calculate_attempt_cost(
        provider="scraperapi",
        mode="premium_proxy_with_js",
        http_status=500,
        clean=False,
        pricing_rules=pricing_rules,
    )
    assert server_err_500["billed"] is False
    assert server_err_500["credits_charged"] == 0.0
    assert server_err_500["cost_usd"] == 0.0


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

    tier1_not_found_404 = calculate_attempt_cost(
        provider="zyte",
        mode="plain_http",
        http_status=404,
        clean=False,
        pricing_rules=pricing_rules,
        tier="tier_1_static",
    )
    assert tier1_not_found_404["billed"] is True
    assert tier1_not_found_404["cost_usd"] == pytest.approx(0.13 / 1000.0)

    unbilled_500 = calculate_attempt_cost(
        provider="zyte",
        mode="plain_http",
        http_status=500,
        clean=False,
        pricing_rules=pricing_rules,
        tier="tier_1_static",
    )
    assert unbilled_500["billed"] is False
    assert unbilled_500["cost_usd"] == 0.0

    unbilled_timeout = calculate_attempt_cost(
        provider="zyte",
        mode="plain_http",
        http_status=None,
        clean=False,
        pricing_rules=pricing_rules,
        tier="tier_1_static",
    )
    assert unbilled_timeout["billed"] is False
    assert unbilled_timeout["cost_usd"] == 0.0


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

    apify_410 = calculate_attempt_cost(
        provider="apify",
        mode="stealth_proxy_with_js",
        http_status=410,
        clean=False,
        pricing_rules=pricing_rules,
        direct_cost_usd=0.0042,
    )
    assert apify_410["billed"] is True
    assert apify_410["credits_charged"] is None
    assert apify_410["cost_usd"] == pytest.approx(0.0042)

    apify_timeout = calculate_attempt_cost(
        provider="apify",
        mode="stealth_proxy_with_js",
        http_status=None,
        clean=False,
        pricing_rules=pricing_rules,
        direct_cost_usd=0.0031,
    )
    assert apify_timeout["billed"] is True
    assert apify_timeout["credits_charged"] is None
    assert apify_timeout["cost_usd"] == pytest.approx(0.0031)

    apify_plain_fallback = calculate_attempt_cost(
        provider="apify",
        mode="plain_http",
        http_status=200,
        clean=True,
        pricing_rules=pricing_rules,
        direct_cost_usd=None,
    )
    assert apify_plain_fallback["billed"] is True
    assert apify_plain_fallback["credits_charged"] is None
    assert apify_plain_fallback["cost_usd"] == pytest.approx(0.20 / 1000.0)

    apify_js_fallback = calculate_attempt_cost(
        provider="apify",
        mode="js_rendering",
        http_status=200,
        clean=True,
        pricing_rules=pricing_rules,
        direct_cost_usd=None,
    )
    assert apify_js_fallback["billed"] is True
    assert apify_js_fallback["credits_charged"] is None
    assert apify_js_fallback["cost_usd"] == pytest.approx(0.50 / 1000.0)

    for pre_start_code in (401, 402, 429):
        pre_start_err = calculate_attempt_cost(
            provider="apify",
            mode="stealth_proxy_with_js",
            http_status=pre_start_code,
            clean=False,
            pricing_rules=pricing_rules,
            direct_cost_usd=None,
        )
        assert pre_start_err["billed"] is False
        assert pre_start_err["credits_charged"] is None
        assert pre_start_err["cost_usd"] == 0.0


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


def test_reported_credits_overrides_static_multiplier_and_falls_back_when_none(
    pricing_rules: dict,
) -> None:
    # ScraperAPI sa-credit-cost=40 overrides static 25x multiplier.
    sa_reported_40 = calculate_attempt_cost(
        provider="scraperapi",
        mode="premium_proxy_with_js",
        http_status=200,
        clean=True,
        pricing_rules=pricing_rules,
        reported_credits=40.0,
    )
    assert sa_reported_40["billed"] is True
    assert sa_reported_40["credits_charged"] == pytest.approx(40.0)
    assert sa_reported_40["cost_usd"] == pytest.approx(40.0 * 0.49 / 1000.0)

    # Reported 0 credits (e.g., ZenRows 400 REQS001 or Scrape.do 502) bills $0.
    zr_reported_zero = calculate_attempt_cost(
        provider="zenrows",
        mode="plain_http",
        http_status=400,
        clean=False,
        pricing_rules=pricing_rules,
        reported_credits=0.0,
    )
    assert zr_reported_zero["billed"] is False
    assert zr_reported_zero["credits_charged"] == 0.0
    assert zr_reported_zero["cost_usd"] == 0.0

    # Missing header (None) falls back cleanly to static credit_multipliers.
    sd_fallback = calculate_attempt_cost(
        provider="scrapedo",
        mode="js_rendering",
        http_status=200,
        clean=False,
        pricing_rules=pricing_rules,
        reported_credits=None,
    )
    assert sd_fallback["billed"] is True
    assert sd_fallback["credits_charged"] == pytest.approx(5.0)
    assert sd_fallback["cost_usd"] == pytest.approx(5.0 * 0.116 / 1000.0)
