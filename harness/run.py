"""CLI entry point for the web scraping and AI data API benchmark harness."""

from __future__ import annotations

import argparse
import asyncio
from collections.abc import Sequence
from datetime import datetime, timezone
import json
import os
from pathlib import Path
import sys

from dotenv import load_dotenv
import httpx

from harness import __version__
from harness.adapters import ADAPTER_REGISTRY, AdapterResult, BaseAdapter
from harness.detector import evaluate_response
from harness.pricing import aggregate_provider_metrics, calculate_attempt_cost

HARNESS_DIR = Path(__file__).resolve().parent
REPO_ROOT = HARNESS_DIR.parent
DEFAULT_URLS_PATH = HARNESS_DIR / "urls.json"
DEFAULT_PRICING_PATH = HARNESS_DIR / "pricing_rules.json"
DEFAULT_OUTPUT_PATH = REPO_ROOT / "results" / "results.json"

REQUIRED_URL_FIELDS: tuple[str, ...] = (
    "id",
    "url",
    "tier",
    "robots_checked_date",
    "expected_markers",
    "min_word_count",
)


def validate_urls_payload(payload: dict) -> list[dict]:
    """Validate urls.json schema and return the list of URL entries."""
    if not isinstance(payload, dict) or not isinstance(payload.get("urls"), list):
        raise ValueError("urls.json must be a JSON object containing a 'urls' list.")

    urls: list[dict] = payload["urls"]
    if not urls:
        raise ValueError("urls.json 'urls' list must not be empty.")

    seen_ids: set[str] = set()
    for idx, entry in enumerate(urls):
        if not isinstance(entry, dict):
            raise ValueError(f"URL entry at index {idx} must be an object.")
        missing = [field for field in REQUIRED_URL_FIELDS if field not in entry]
        if missing:
            raise ValueError(
                f"URL entry at index {idx} is missing required fields: {', '.join(missing)}"
            )
        url_id = entry["id"]
        if not isinstance(url_id, str) or not url_id.strip():
            raise ValueError(f"URL entry at index {idx} has an invalid 'id'.")
        if url_id in seen_ids:
            raise ValueError(f"Duplicate URL id in urls.json: {url_id}")
        seen_ids.add(url_id)

        target_url = entry["url"]
        if not isinstance(target_url, str) or not target_url.startswith(("http://", "https://")):
            raise ValueError(f"URL entry '{url_id}' must specify an http(s) 'url'.")

        tier = entry["tier"]
        if not isinstance(tier, str) or not tier.strip():
            raise ValueError(f"URL entry '{url_id}' has an invalid 'tier'.")

        robots_date = entry["robots_checked_date"]
        if not isinstance(robots_date, str) or not robots_date.strip():
            raise ValueError(
                f"URL entry '{url_id}' must have a non-empty 'robots_checked_date'."
            )

        markers = entry["expected_markers"]
        if (
            not isinstance(markers, list)
            or not markers
            or not all(isinstance(m, str) and m.strip() for m in markers)
        ):
            raise ValueError(
                f"URL entry '{url_id}' must define a non-empty string list 'expected_markers'."
            )

        min_words = entry["min_word_count"]
        if not isinstance(min_words, int) or isinstance(min_words, bool) or min_words < 1:
            raise ValueError(
                f"URL entry '{url_id}' must define an integer 'min_word_count' >= 1."
            )

    return urls


def validate_pricing_payload(pricing_payload: dict, selected_providers: list[str]) -> dict:
    """Validate pricing_rules.json covers every selected provider."""
    if not isinstance(pricing_payload, dict) or not isinstance(
        pricing_payload.get("providers"), dict
    ):
        raise ValueError("pricing_rules.json must contain a 'providers' object.")

    providers_cfg = pricing_payload["providers"]
    for name in selected_providers:
        if name not in providers_cfg:
            raise ValueError(
                f"Provider '{name}' is missing from pricing_rules.json 'providers'."
            )
    return pricing_payload


def resolve_selected_providers(raw_providers: str | None) -> list[str]:
    """Parse --providers comma-separated argument and validate against ADAPTER_REGISTRY."""
    if raw_providers is None:
        return list(ADAPTER_REGISTRY.keys())

    names = [part.strip().lower() for part in raw_providers.split(",") if part.strip()]
    if not names:
        raise ValueError("--providers did not specify any valid provider names.")

    unknown = [name for name in names if name not in ADAPTER_REGISTRY]
    if unknown:
        known_str = ", ".join(ADAPTER_REGISTRY.keys())
        raise ValueError(
            f"Unknown provider(s): {', '.join(unknown)}. Valid providers: {known_str}"
        )

    # Preserve order while deduplicating.
    deduped: list[str] = []
    for name in names:
        if name not in deduped:
            deduped.append(name)
    return deduped


def build_run_record(
    adapter_result: AdapterResult,
    evaluation: dict,
    cost_info: dict,
) -> dict:
    """Serialize a single attempt into metadata-only output (raw_body stripped)."""
    content_bytes = (
        adapter_result.content_bytes
        if adapter_result.content_bytes > 0
        else evaluation["content_bytes"]
    )
    return {
        "provider": adapter_result.provider,
        "url_id": adapter_result.url_id,
        "tier": adapter_result.tier,
        "mode_used": adapter_result.mode_used,
        "http_status": adapter_result.http_status,
        "status": evaluation["status"],
        "clean": evaluation["clean"],
        "block_reason": evaluation["block_reason"],
        "latency_ms": adapter_result.latency_ms,
        "content_bytes": content_bytes,
        "word_count": evaluation["word_count"],
        "matched_markers": evaluation["matched_markers"],
        "billed": cost_info["billed"],
        "credits_charged": cost_info["credits_charged"],
        "reported_credits": adapter_result.reported_credits,
        "cost_usd": cost_info["cost_usd"],
        "error": adapter_result.error,
    }


def build_results_payload(
    selected_providers: list[str],
    selected_urls: list[dict],
    run_records: list[dict],
    pricing_rules: dict,
    run_id: str | None = None,
    timestamp_utc: str | None = None,
) -> dict:
    """Construct the canonical SPEC.md results/results.json payload."""
    now = datetime.now(timezone.utc)
    ts = timestamp_utc or now.strftime("%Y-%m-%dT%H:%M:%SZ")
    rid = run_id or now.strftime("%Y%m%dT%H%M%SZ")

    providers_cfg = pricing_rules.get("providers", {})
    provider_summaries: list[dict] = []
    for provider_name in selected_providers:
        p_cfg = providers_cfg.get(provider_name, {})
        metrics = aggregate_provider_metrics(provider_name, run_records)
        provider_summaries.append(
            {
                "provider_id": provider_name,
                "provider_name": p_cfg.get("display_name", provider_name),
                "product_tested": p_cfg.get("product_endpoint", ""),
                **metrics,
            }
        )

    return {
        "run_id": rid,
        "timestamp_utc": ts,
        "harness_version": __version__,
        "url_count": len(selected_urls),
        "providers": provider_summaries,
        "runs": run_records,
    }


async def _execute_live_benchmark(
    selected_providers: list[str],
    selected_urls: list[dict],
    pricing_rules: dict,
    concurrency: int,
) -> list[dict]:
    semaphore = asyncio.Semaphore(concurrency)

    async def _run_one(
        client: httpx.AsyncClient,
        adapter: BaseAdapter,
        url_entry: dict,
    ) -> dict:
        async with semaphore:
            adapter_result = await adapter.fetch(client, url_entry)
            evaluation = evaluate_response(
                body=adapter_result.raw_body,
                http_status=adapter_result.http_status,
                url_entry=url_entry,
                error=adapter_result.error,
            )
            cost_info = calculate_attempt_cost(
                provider=adapter.name,
                mode=adapter_result.mode_used,
                http_status=adapter_result.http_status,
                clean=evaluation["clean"],
                pricing_rules=pricing_rules,
                direct_cost_usd=adapter_result.direct_cost_usd,
                tier=url_entry["tier"],
            )
            return build_run_record(adapter_result, evaluation, cost_info)

    async with httpx.AsyncClient(follow_redirects=True) as client:
        tasks = [
            _run_one(client, ADAPTER_REGISTRY[provider_name], url_entry)
            for url_entry in selected_urls
            for provider_name in selected_providers
        ]
        return list(await asyncio.gather(*tasks))


def _print_dry_run_report(
    selected_providers: list[str],
    all_urls: list[dict],
    selected_urls: list[dict],
    pricing_rules: dict,
) -> None:
    print(f"Dry-run validation: total_urls={len(all_urls)}, selected_urls={len(selected_urls)}")
    print(f"Validated providers ({len(selected_providers)}): {', '.join(selected_providers)}")

    for provider_name in selected_providers:
        adapter = ADAPTER_REGISTRY[provider_name]
        # Exercise pricing calculation across every selected URL tier without network calls.
        for url_entry in selected_urls:
            mode = adapter.select_mode(url_entry["tier"])
            calculate_attempt_cost(
                provider=provider_name,
                mode=mode,
                http_status=200,
                clean=True,
                pricing_rules=pricing_rules,
                tier=url_entry["tier"],
            )

        req_vars = adapter.required_env_vars()
        missing = set(adapter.missing_env_vars())
        present_vars = [v for v in req_vars if v not in missing]
        missing_vars = [v for v in req_vars if v in missing]
        print(
            f"  - {provider_name}: "
            f"env_present=[{', '.join(present_vars) or 'none'}] "
            f"env_missing=[{', '.join(missing_vars) or 'none'}]"
        )

    print("DRY_RUN_OK")


def build_arg_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        description="Run the open-source web scraping & AI data API benchmark."
    )
    parser.add_argument(
        "--dry-run",
        action="store_true",
        help="Validate urls.json, pricing_rules.json, and adapters without making network calls.",
    )
    parser.add_argument(
        "--limit",
        type=int,
        default=None,
        help="Slice the first N URLs from urls.json.",
    )
    parser.add_argument(
        "--providers",
        type=str,
        default=None,
        help="Comma-separated subset of providers (default: all 6).",
    )
    parser.add_argument(
        "--concurrency",
        type=int,
        default=3,
        help="Maximum concurrent provider requests (default: 3).",
    )
    parser.add_argument(
        "--output",
        type=Path,
        default=DEFAULT_OUTPUT_PATH,
        help="Destination path for metadata JSON output (default: results/results.json).",
    )
    parser.add_argument(
        "--urls-file",
        type=Path,
        default=DEFAULT_URLS_PATH,
        help="Path to urls.json.",
    )
    parser.add_argument(
        "--pricing-file",
        type=Path,
        default=DEFAULT_PRICING_PATH,
        help="Path to pricing_rules.json.",
    )
    parser.add_argument(
        "--no-dotenv",
        action="store_true",
        help="Skip loading local .env file.",
    )
    return parser


def main(argv: Sequence[str] | None = None, *, use_dotenv: bool = True) -> int:
    parser = build_arg_parser()
    args = parser.parse_args(argv)

    if use_dotenv and not args.no_dotenv:
        dotenv_path = REPO_ROOT / ".env"
        if dotenv_path.is_file():
            load_dotenv(dotenv_path=dotenv_path, override=False)

    try:
        if args.limit is not None and args.limit < 1:
            raise ValueError("--limit must be >= 1.")
        if args.concurrency < 1:
            raise ValueError("--concurrency must be >= 1.")

        selected_providers = resolve_selected_providers(args.providers)

        with args.urls_file.open("r", encoding="utf-8") as fh:
            urls_payload = json.load(fh)
        all_urls = validate_urls_payload(urls_payload)

        with args.pricing_file.open("r", encoding="utf-8") as fh:
            pricing_payload = json.load(fh)
        pricing_rules = validate_pricing_payload(pricing_payload, selected_providers)

        selected_urls = all_urls[: args.limit] if args.limit is not None else all_urls
    except (OSError, json.JSONDecodeError, ValueError, KeyError) as exc:
        print(f"Validation error: {exc}", file=sys.stderr)
        return 1

    if args.dry_run:
        _print_dry_run_report(
            selected_providers=selected_providers,
            all_urls=all_urls,
            selected_urls=selected_urls,
            pricing_rules=pricing_rules,
        )
        return 0

    # Live run requires credentials for all selected providers before making API calls.
    missing_by_provider: dict[str, list[str]] = {}
    for provider_name in selected_providers:
        missing = ADAPTER_REGISTRY[provider_name].missing_env_vars()
        if missing:
            missing_by_provider[provider_name] = missing

    if missing_by_provider:
        details = "; ".join(
            f"{prov}: {', '.join(vars_)}" for prov, vars_ in missing_by_provider.items()
        )
        print(
            f"Missing required environment variables for live run ({details}). "
            "Populate .env or use --providers / --dry-run.",
            file=sys.stderr,
        )
        return 1

    run_records = asyncio.run(
        _execute_live_benchmark(
            selected_providers=selected_providers,
            selected_urls=selected_urls,
            pricing_rules=pricing_rules,
            concurrency=args.concurrency,
        )
    )
    payload = build_results_payload(
        selected_providers=selected_providers,
        selected_urls=selected_urls,
        run_records=run_records,
        pricing_rules=pricing_rules,
    )

    output_path: Path = args.output
    if not output_path.is_absolute():
        output_path = Path.cwd() / output_path
    output_path.parent.mkdir(parents=True, exist_ok=True)
    with output_path.open("w", encoding="utf-8", newline="\n") as fh:
        json.dump(payload, fh, indent=2)
        fh.write("\n")

    print(
        f"Benchmark complete: wrote {len(run_records)} run records across "
        f"{len(selected_providers)} providers to {output_path}"
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
