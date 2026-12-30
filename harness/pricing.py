"""Pricing rules evaluation and provider-level metric aggregation."""

from __future__ import annotations

import math

# Zyte assigns per-domain difficulty tiers dynamically at runtime without publishing
# a static domain-to-tier list. We heuristically map our 4 benchmark difficulty tiers
# onto Zyte's 5 pricing tiers, mapping tier_4_antibot to tier_5_advanced because
# strict Cloudflare/DataDome/PerimeterX targets sit in Zyte's highest anti-bot tier.
ZYTE_TIER_MAP: dict[str, str] = {
    "tier_1_static": "tier_1_simple",
    "tier_2_js_spa": "tier_2_easy",
    "tier_3_ecommerce": "tier_3_moderate",
    "tier_4_antibot": "tier_5_advanced",
}


def _is_attempt_billed(
    http_status: int | None,
    clean: bool,
    billing_on_status: dict,
) -> bool:
    if http_status is None:
        return bool(billing_on_status.get("timeout_no_doc", False))
    if http_status == 200:
        key = "http_200_clean" if clean else "http_200_soft_block"
        return bool(billing_on_status.get(key, True))
    if 200 < http_status < 300:
        return bool(billing_on_status.get("http_200_soft_block", True))
    if http_status in (401, 403, 429):
        return bool(billing_on_status.get("http_401_403_429", False))
    if http_status == 404:
        return bool(billing_on_status.get("http_404", False))
    if http_status == 410:
        return bool(
            billing_on_status.get(
                "http_410",
                billing_on_status.get("http_404", False),
            )
        )
    if 400 <= http_status < 500:
        return bool(billing_on_status.get("http_401_403_429", False))
    return bool(billing_on_status.get("http_500", False))


def _resolve_multiplier(credit_multipliers: dict, mode: str) -> float:
    fallback = credit_multipliers.get("plain_http", 1)
    default_val = float(fallback) if isinstance(fallback, (int, float)) and not isinstance(fallback, bool) else 1.0
    candidate = credit_multipliers.get(mode, default_val)
    if isinstance(candidate, (int, float)) and not isinstance(candidate, bool):
        return float(candidate)
    return default_val


def calculate_attempt_cost(
    provider: str,
    mode: str,
    http_status: int | None,
    clean: bool,
    pricing_rules: dict,
    direct_cost_usd: float | None = None,
    tier: str | None = None,
    reported_credits: float | None = None,
) -> dict:
    """Calculate whether a single attempt is billed, credits charged, and USD cost."""
    providers_cfg = pricing_rules.get("providers", pricing_rules)
    if provider not in providers_cfg:
        raise KeyError(f"Unknown provider in pricing_rules: {provider}")

    provider_cfg = providers_cfg[provider]
    billing_rules = provider_cfg.get("billing_on_status", {})
    billed = _is_attempt_billed(http_status, clean, billing_rules)

    if direct_cost_usd is not None:
        return {
            "billed": billed,
            "credits_charged": None,
            "cost_usd": round(float(direct_cost_usd), 8) if billed else 0.0,
        }

    # Pre-start Apify API rejections (401/402/429) do not launch an Actor run and bill $0.
    if provider == "apify" and http_status in (401, 402, 429):
        return {
            "billed": False,
            "credits_charged": None,
            "cost_usd": 0.0,
        }

    entry_plan = provider_cfg.get("entry_paid_plan", {})

    pricing_model = provider_cfg.get("pricing_model", "")

    has_valid_reported = (
        reported_credits is not None
        and not isinstance(reported_credits, bool)
        and math.isfinite(float(reported_credits))
        and float(reported_credits) >= 0.0
    )

    # Credit-multiplier subscription providers (Firecrawl, ScraperAPI, Scrape.do, ZenRows)
    if pricing_model == "credits_subscription" or "base_usd_per_1k_credits" in entry_plan:
        base_per_1k = float(entry_plan["base_usd_per_1k_credits"])
        if has_valid_reported:
            credits_used = float(reported_credits)  # type: ignore[arg-type]
            if credits_used <= 0.0:
                return {"billed": False, "credits_charged": 0.0, "cost_usd": 0.0}
            return {
                "billed": True,
                "credits_charged": credits_used,
                "cost_usd": round(credits_used * (base_per_1k / 1000.0), 8),
            }
        multiplier = _resolve_multiplier(provider_cfg.get("credit_multipliers", {}), mode)
        if not billed:
            return {"billed": False, "credits_charged": 0.0, "cost_usd": 0.0}
        cost_usd = round(multiplier * (base_per_1k / 1000.0), 8)
        return {
            "billed": True,
            "credits_charged": multiplier,
            "cost_usd": cost_usd,
        }

    # Zyte dynamic domain-tier pricing
    if "tiered_usd_per_1k" in provider_cfg:
        if not billed:
            return {"billed": False, "credits_charged": None, "cost_usd": 0.0}
        tiered_cfg = provider_cfg["tiered_usd_per_1k"]
        table_name = (
            "http_only_by_site_tier"
            if mode == "plain_http"
            else "browser_render_by_site_tier"
        )
        zyte_tier = ZYTE_TIER_MAP.get(tier or "", "tier_1_simple")
        rate_per_1k = float(tiered_cfg[table_name][zyte_tier])
        return {
            "billed": True,
            "credits_charged": None,
            "cost_usd": round(rate_per_1k / 1000.0, 8),
        }

    # Generic per-1k-requests pricing model support
    if "base_usd_per_1k_requests" in entry_plan:
        base_per_1k = float(entry_plan["base_usd_per_1k_requests"])
        if has_valid_reported:
            credits_used = float(reported_credits)  # type: ignore[arg-type]
            if credits_used <= 0.0:
                return {"billed": False, "credits_charged": 0.0, "cost_usd": 0.0}
            return {
                "billed": True,
                "credits_charged": credits_used,
                "cost_usd": round((base_per_1k / 1000.0) * credits_used, 8),
            }
        multiplier = _resolve_multiplier(provider_cfg.get("credit_multipliers", {}), mode)
        if not billed:
            return {"billed": False, "credits_charged": 0.0, "cost_usd": 0.0}
        cost_usd = round((base_per_1k / 1000.0) * multiplier, 8)
        return {
            "billed": True,
            "credits_charged": multiplier,
            "cost_usd": cost_usd,
        }

    # Compute-unit fallback (e.g., Apify if usageTotalUsd was unavailable)
    if "estimated_usd_per_1k" in provider_cfg:
        if not billed:
            return {"billed": False, "credits_charged": None, "cost_usd": 0.0}
        est = provider_cfg["estimated_usd_per_1k"]
        rate_per_1k = (
            float(est["raw_http_crawler"])
            if mode == "plain_http"
            else float(est["headless_browser_low"])
        )
        return {
            "billed": True,
            "credits_charged": None,
            "cost_usd": round(rate_per_1k / 1000.0, 8),
        }

    raise ValueError(f"Unsupported pricing configuration for provider: {provider}")


def _percentile(sorted_values: list[float], pct: float) -> float | None:
    if not sorted_values:
        return None
    if len(sorted_values) == 1:
        return round(sorted_values[0], 2)
    pos = (pct / 100.0) * (len(sorted_values) - 1)
    lo = int(math.floor(pos))
    hi = int(math.ceil(pos))
    interpolated = sorted_values[lo] + (pos - lo) * (sorted_values[hi] - sorted_values[lo])
    return round(interpolated, 2)


def aggregate_provider_metrics(provider: str, runs: list[dict]) -> dict:
    """Aggregate success rate, soft-block rate, latency percentiles, and effective clean cost."""
    provider_runs = [
        r
        for r in runs
        if r.get("provider", r.get("provider_id", provider)) == provider
    ]

    total_attempts = len(provider_runs)
    clean_count = 0
    soft_block_count = 0
    hard_error_count = 0
    latencies: list[float] = []
    raw_total_cost = 0.0

    for rec in provider_runs:
        status = rec.get("status") or rec.get("classification")
        if status == "clean" or (status is None and rec.get("clean") is True):
            clean_count += 1
        elif status == "soft_block":
            soft_block_count += 1
        else:
            hard_error_count += 1

        if rec.get("latency_ms") is not None:
            latencies.append(float(rec["latency_ms"]))

        cost_val = rec.get("cost_usd", rec.get("billed_cost_usd", 0.0))
        if cost_val is not None:
            raw_total_cost += float(cost_val)

    latencies.sort()
    total_cost_usd = round(raw_total_cost, 8)
    success_rate_pct = (
        round((clean_count / total_attempts) * 100.0, 2) if total_attempts > 0 else 0.0
    )
    soft_block_rate_pct = (
        round((soft_block_count / total_attempts) * 100.0, 2) if total_attempts > 0 else 0.0
    )
    effective_cost_per_1k_clean_usd = (
        round((total_cost_usd / clean_count) * 1000.0, 4) if clean_count > 0 else None
    )

    return {
        "provider": provider,
        "total_attempts": total_attempts,
        "clean_count": clean_count,
        "soft_block_count": soft_block_count,
        "hard_error_count": hard_error_count,
        "success_rate_pct": success_rate_pct,
        "soft_block_rate_pct": soft_block_rate_pct,
        "p50_latency_ms": _percentile(latencies, 50.0),
        "p95_latency_ms": _percentile(latencies, 95.0),
        "total_cost_usd": total_cost_usd,
        "effective_cost_per_1k_clean_usd": effective_cost_per_1k_clean_usd,
    }
