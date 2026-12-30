"""CLI entry point for the web scraping and AI data API benchmark harness."""

from __future__ import annotations

import argparse
import asyncio
from collections.abc import Sequence
from datetime import datetime, timezone
import json
import os
from pathlib import Path
import subprocess
import sys

from dotenv import load_dotenv
import httpx

from harness import __version__
from harness.adapters import ADAPTER_REGISTRY, AdapterResult, BaseAdapter
from harness.adapters.base import extract_cost_headers
from harness.detector import (
    evaluate_response_with_trace,
    extract_text_and_title,
)
from harness.pricing import aggregate_provider_metrics, calculate_attempt_cost

HARNESS_DIR = Path(__file__).resolve().parent
REPO_ROOT = HARNESS_DIR.parent
DEFAULT_URLS_PATH = HARNESS_DIR / "urls.json"
DEFAULT_PRICING_PATH = HARNESS_DIR / "pricing_rules.json"
DEFAULT_OUTPUT_PATH = REPO_ROOT / "results" / "results.json"

TIER_ALIASES: dict[str, str] = {
    "t1": "tier_1_static",
    "tier_1_static": "tier_1_static",
    "t2": "tier_2_js_spa",
    "tier_2_js_spa": "tier_2_js_spa",
    "t3": "tier_3_ecommerce",
    "tier_3_ecommerce": "tier_3_ecommerce",
    "t4": "tier_4_antibot",
    "tier_4_antibot": "tier_4_antibot",
}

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


def resolve_selected_tiers(raw_tiers: str | None) -> list[str] | None:
    """Parse --tier (e.g. t1, t2,t4, tier_4_antibot) into canonical tier IDs."""
    if raw_tiers is None:
        return None
    parts = [part.strip().lower() for part in raw_tiers.split(",") if part.strip()]
    if not parts:
        raise ValueError("--tier did not specify any valid tier names.")
    resolved: list[str] = []
    unknown: list[str] = []
    for part in parts:
        canonical = TIER_ALIASES.get(part)
        if canonical is None:
            unknown.append(part)
        elif canonical not in resolved:
            resolved.append(canonical)
    if unknown:
        raise ValueError(
            f"Unknown tier(s): {', '.join(unknown)}. Valid tiers: t1, t2, t3, t4 "
            "(or tier_1_static, tier_2_js_spa, tier_3_ecommerce, tier_4_antibot)."
        )
    return resolved


def resolve_selected_url_ids(raw_urls: str | None, all_urls: list[dict]) -> list[str] | None:
    """Parse --url comma-separated URL IDs and validate against urls.json."""
    if raw_urls is None:
        return None
    ids = [part.strip() for part in raw_urls.split(",") if part.strip()]
    if not ids:
        raise ValueError("--url did not specify any valid URL IDs.")
    known_ids = {entry["id"] for entry in all_urls}
    unknown = [uid for uid in ids if uid not in known_ids]
    if unknown:
        raise ValueError(f"Unknown URL id(s) for --url: {', '.join(unknown)}")
    deduped: list[str] = []
    for uid in ids:
        if uid not in deduped:
            deduped.append(uid)
    return deduped


def load_failed_pairs(results_path: Path) -> dict[tuple[str, str], dict]:
    """Load non-clean (provider, url_id) attempt records from an existing results JSON file."""
    with results_path.open("r", encoding="utf-8") as fh:
        payload = json.load(fh)
    runs = payload.get("runs")
    if not isinstance(runs, list):
        raise ValueError(
            f"--only-failed file '{results_path}' must be a JSON object with a 'runs' list."
        )
    failed: dict[tuple[str, str], dict] = {}
    for rec in runs:
        if not isinstance(rec, dict):
            continue
        provider = rec.get("provider")
        url_id = rec.get("url_id")
        if not isinstance(provider, str) or not isinstance(url_id, str):
            continue
        is_clean = rec.get("clean") is True and rec.get("status", "clean") == "clean"
        if not is_clean:
            failed[(provider, url_id)] = rec
    return failed


def build_attempt_plan(
    selected_providers: list[str],
    selected_urls: list[dict],
    failed_pairs: dict[tuple[str, str], dict] | None = None,
) -> list[tuple[str, dict]]:
    """Build URL-major, provider-minor attempt plan, optionally filtered to failed pairs."""
    plan: list[tuple[str, dict]] = []
    for url_entry in selected_urls:
        for provider_name in selected_providers:
            if failed_pairs is None or (provider_name, url_entry["id"]) in failed_pairs:
                plan.append((provider_name, url_entry))
    return plan


def resolve_output_path(
    *,
    output_arg: Path | None,
    is_filtered: bool,
    write_results: bool,
    run_id: str,
) -> Path:
    """Resolve output JSON path while enforcing the filtered-run file-clobber guard."""
    if write_results and output_arg is None:
        raise ValueError("--write-results requires --output <path> to be specified explicitly.")

    default_results_resolved = DEFAULT_OUTPUT_PATH.resolve()

    if output_arg is not None:
        resolved = output_arg if output_arg.is_absolute() else (Path.cwd() / output_arg)
        if is_filtered and resolved.resolve() == default_results_resolved and not write_results:
            raise ValueError(
                "Filtered diagnostic runs must not overwrite results/results.json. "
                "Omit --output to use results/diagnostic_<timestamp>.json, pass a different --output, "
                "or pass both --write-results and explicit --output."
            )
        return resolved

    if is_filtered:
        return REPO_ROOT / "results" / f"diagnostic_{run_id}.json"

    return DEFAULT_OUTPUT_PATH


def write_raw_diagnostic_artifact(
    save_raw_dir: Path,
    run_id: str,
    adapter_result: AdapterResult,
    evaluation_with_trace: dict,
    cost_info: dict,
) -> Path:
    """Write full per-attempt raw body, headers, redacted request spec, and validator trace."""
    visible_text, title_text = extract_text_and_title(adapter_result.raw_body or "")
    resp_headers = adapter_result.response_headers or {}
    payload = {
        "run_id": run_id,
        "provider": adapter_result.provider,
        "url_id": adapter_result.url_id,
        "tier": adapter_result.tier,
        "mode_used": adapter_result.mode_used,
        "latency_ms": adapter_result.latency_ms,
        "request_spec": adapter_result.request_spec,
        "http_status": adapter_result.http_status,
        "error": adapter_result.error,
        "response_headers": resp_headers,
        "cost_headers": extract_cost_headers(resp_headers),
        "reported_credits": adapter_result.reported_credits,
        "direct_cost_usd": adapter_result.direct_cost_usd,
        "cost_info": cost_info,
        "content_bytes": (
            adapter_result.content_bytes
            if adapter_result.content_bytes > 0
            else evaluation_with_trace["content_bytes"]
        ),
        "title": title_text,
        "visible_text": visible_text,
        "raw_body": adapter_result.raw_body,
        "validator_trace": evaluation_with_trace,
    }
    target_dir = save_raw_dir / run_id
    target_dir.mkdir(parents=True, exist_ok=True)
    out_file = target_dir / f"{adapter_result.provider}__{adapter_result.url_id}.json"
    with out_file.open("w", encoding="utf-8", newline="\n") as fh:
        json.dump(payload, fh, indent=2)
        fh.write("\n")
    return out_file


def resolve_git_sha(repo_root: Path = REPO_ROOT) -> str | None:
    """Return the current 40-char git HEAD commit SHA, or None if unavailable."""
    try:
        proc = subprocess.run(
            ["git", "rev-parse", "HEAD"],
            cwd=str(repo_root),
            capture_output=True,
            text=True,
            timeout=5,
            check=False,
        )
        sha = proc.stdout.strip()
        if proc.returncode == 0 and len(sha) == 40:
            return sha
    except Exception:
        pass
    return None


def build_run_record(
    adapter_result: AdapterResult,
    evaluation: dict,
    cost_info: dict,
    *,
    started_at_utc: str | None = None,
    finished_at_utc: str | None = None,
) -> dict:
    """Serialize a single attempt into metadata-only output (raw_body stripped)."""
    content_bytes = (
        adapter_result.content_bytes
        if adapter_result.content_bytes > 0
        else evaluation["content_bytes"]
    )
    record: dict = {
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
    if started_at_utc is not None:
        record["started_at_utc"] = started_at_utc
    if finished_at_utc is not None:
        record["finished_at_utc"] = finished_at_utc
    return record


def build_results_payload(
    selected_providers: list[str],
    selected_urls: list[dict],
    run_records: list[dict],
    pricing_rules: dict,
    run_id: str | None = None,
    timestamp_utc: str | None = None,
    git_sha: str | None = None,
) -> dict:
    """Construct the canonical SPEC.md results/results.json payload."""
    now = datetime.now(timezone.utc)
    ts = timestamp_utc or now.strftime("%Y-%m-%dT%H:%M:%SZ")
    rid = run_id or now.strftime("%Y%m%dT%H%M%SZ")
    resolved_sha = git_sha if git_sha is not None else resolve_git_sha()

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
        "git_sha": resolved_sha,
        "pricing_basis": "entry_paid_plan_with_reported_credits",
        "url_count": len(selected_urls),
        "providers": provider_summaries,
        "runs": run_records,
    }


async def _execute_live_benchmark(
    attempt_plan: list[tuple[str, dict]],
    pricing_rules: dict,
    concurrency: int,
    per_provider_concurrency: int,
    run_id: str,
    save_raw_dir: Path | None = None,
) -> list[dict]:
    global_sem = asyncio.Semaphore(concurrency)
    provider_sems: dict[str, asyncio.Semaphore] = {}

    def _provider_sem(provider_name: str) -> asyncio.Semaphore:
        sem = provider_sems.get(provider_name)
        if sem is None:
            sem = asyncio.Semaphore(per_provider_concurrency)
            provider_sems[provider_name] = sem
        return sem

    async def _run_one(
        client: httpx.AsyncClient,
        adapter: BaseAdapter,
        url_entry: dict,
    ) -> dict:
        async with _provider_sem(adapter.name):
            async with global_sem:
                started_at = datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
                adapter_result = await adapter.fetch(client, url_entry)
                finished_at = datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
                evaluation = evaluate_response_with_trace(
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
                    reported_credits=adapter_result.reported_credits,
                )
                if save_raw_dir is not None:
                    write_raw_diagnostic_artifact(
                        save_raw_dir=save_raw_dir,
                        run_id=run_id,
                        adapter_result=adapter_result,
                        evaluation_with_trace=evaluation,
                        cost_info=cost_info,
                    )
                return build_run_record(
                    adapter_result,
                    evaluation,
                    cost_info,
                    started_at_utc=started_at,
                    finished_at_utc=finished_at,
                )

    async with httpx.AsyncClient(follow_redirects=True) as client:
        tasks = [
            _run_one(client, ADAPTER_REGISTRY[provider_name], url_entry)
            for provider_name, url_entry in attempt_plan
        ]
        return list(await asyncio.gather(*tasks))


def _print_dry_run_report(
    selected_providers: list[str],
    all_urls: list[dict],
    selected_urls: list[dict],
    attempt_plan: list[tuple[str, dict]],
    pricing_rules: dict,
    output_path: Path,
    failed_pairs: dict[tuple[str, str], dict] | None = None,
    save_raw_dir: Path | None = None,
) -> None:
    print(
        f"Dry-run validation: total_urls={len(all_urls)}, "
        f"selected_urls={len(selected_urls)}, planned_attempts={len(attempt_plan)}"
    )
    print(f"Validated providers ({len(selected_providers)}): {', '.join(selected_providers)}")
    print(f"Output path: {output_path}")
    if save_raw_dir is not None:
        print(f"Save-raw dir: {save_raw_dir}")

    attempts_by_provider: dict[str, list[dict]] = {p: [] for p in selected_providers}
    for provider_name, url_entry in attempt_plan:
        attempts_by_provider[provider_name].append(url_entry)

    for provider_name in selected_providers:
        adapter = ADAPTER_REGISTRY[provider_name]
        provider_urls = attempts_by_provider.get(provider_name, [])
        retry_policy = adapter.retry_policy_summary()
        req_vars = adapter.required_env_vars()
        missing = set(adapter.missing_env_vars())
        present_vars = [v for v in req_vars if v not in missing]
        missing_vars = [v for v in req_vars if v in missing]

        attempt_lines: list[str] = []
        total_modeled_credits: float = 0.0
        has_credit_model = False
        total_modeled_usd: float = 0.0
        prior_reported_credits: float = 0.0
        has_prior_reported = False

        for url_entry in provider_urls:
            mode = adapter.select_mode(url_entry["tier"])
            cost_info = calculate_attempt_cost(
                provider=provider_name,
                mode=mode,
                http_status=200,
                clean=True,
                pricing_rules=pricing_rules,
                tier=url_entry["tier"],
            )
            mod_cr = cost_info["credits_charged"]
            mod_usd = float(cost_info["cost_usd"])
            total_modeled_usd += mod_usd
            if mod_cr is not None:
                has_credit_model = True
                total_modeled_credits += float(mod_cr)

            req_spec = adapter.describe_request(url_entry)
            cr_str = f"{mod_cr:g}" if mod_cr is not None else "n/a"
            extra = ""
            if failed_pairs is not None:
                prior = failed_pairs.get((provider_name, url_entry["id"]))
                if prior is not None:
                    prior_rc = prior.get("reported_credits")
                    if isinstance(prior_rc, (int, float)):
                        has_prior_reported = True
                        prior_reported_credits += float(prior_rc)
                    extra = (
                        f" | prior_status={prior.get('status')} "
                        f"prior_reason={prior.get('block_reason')} "
                        f"prior_reported_credits={prior_rc}"
                    )
            attempt_lines.append(
                f"    - {url_entry['id']} ({url_entry['tier']}): mode={mode} "
                f"modeled_credits={cr_str} modeled_usd=${mod_usd:.6f}{extra} "
                f"request={json.dumps(req_spec, separators=(',', ':'))}"
            )

        credits_summary = f"{total_modeled_credits:g}" if has_credit_model else "n/a"
        prior_summary = (
            f" prior_reported_credits={prior_reported_credits:g}"
            if has_prior_reported
            else ""
        )
        print(
            f"  - {provider_name}: "
            f"attempts={len(provider_urls)} "
            f"timeout={adapter.timeout_seconds:g}s "
            f"retry={retry_policy['max_attempts']}x{tuple(retry_policy['delays_seconds'])}s({retry_policy['retry_on']}) "
            f"modeled_credits={credits_summary} modeled_usd=${total_modeled_usd:.6f}{prior_summary} "
            f"env_present=[{', '.join(present_vars) or 'none'}] "
            f"env_missing=[{', '.join(missing_vars) or 'none'}]"
        )
        for line in attempt_lines:
            print(line)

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
        "--provider",
        dest="providers",
        type=str,
        default=None,
        help="Comma-separated subset of providers (default: all 6).",
    )
    parser.add_argument(
        "--tier",
        type=str,
        default=None,
        help="Filter URLs by tier (comma-separated: t1, t2, t3, t4 or canonical tier IDs).",
    )
    parser.add_argument(
        "--url",
        type=str,
        default=None,
        help="Filter URLs by exact url_id (comma-separated).",
    )
    parser.add_argument(
        "--only-failed",
        nargs="?",
        const=DEFAULT_OUTPUT_PATH,
        default=None,
        type=Path,
        help=(
            "Run only non-clean (provider, url_id) attempts from a prior results JSON "
            "(default: results/results.json)."
        ),
    )
    parser.add_argument(
        "--concurrency",
        type=int,
        default=3,
        help="Maximum global concurrent provider requests (default: 3).",
    )
    parser.add_argument(
        "--per-provider-concurrency",
        type=int,
        default=2,
        help="Maximum concurrent requests per individual provider (default: 2).",
    )
    parser.add_argument(
        "--output",
        type=Path,
        default=None,
        help=(
            "Destination path for metadata JSON output (default: results/results.json for full runs; "
            "results/diagnostic_<timestamp>.json for filtered runs)."
        ),
    )
    parser.add_argument(
        "--write-results",
        action="store_true",
        help=(
            "Explicitly allow a filtered diagnostic run to write to results/results.json "
            "(requires --output to be passed explicitly)."
        ),
    )
    parser.add_argument(
        "--save-raw",
        type=Path,
        default=None,
        help=(
            "Directory (e.g. debug/) to save per-attempt raw body, headers, redacted request spec, "
            "visible text, and full validator trace JSON files."
        ),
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

    now = datetime.now(timezone.utc)
    run_id = now.strftime("%Y%m%dT%H%M%SZ")
    timestamp_utc = now.strftime("%Y-%m-%dT%H:%M:%SZ")

    try:
        if args.limit is not None and args.limit < 1:
            raise ValueError("--limit must be >= 1.")
        if args.concurrency < 1:
            raise ValueError("--concurrency must be >= 1.")
        if args.per_provider_concurrency < 1:
            raise ValueError("--per-provider-concurrency must be >= 1.")

        selected_providers = resolve_selected_providers(args.providers)

        with args.urls_file.open("r", encoding="utf-8") as fh:
            urls_payload = json.load(fh)
        all_urls = validate_urls_payload(urls_payload)

        with args.pricing_file.open("r", encoding="utf-8") as fh:
            pricing_payload = json.load(fh)
        pricing_rules = validate_pricing_payload(pricing_payload, selected_providers)

        selected_tiers = resolve_selected_tiers(args.tier)
        selected_url_ids = resolve_selected_url_ids(args.url, all_urls)

        filtered_urls = all_urls
        if selected_tiers is not None:
            tier_set = set(selected_tiers)
            filtered_urls = [u for u in filtered_urls if u["tier"] in tier_set]
        if selected_url_ids is not None:
            url_set = set(selected_url_ids)
            filtered_urls = [u for u in filtered_urls if u["id"] in url_set]
        if args.limit is not None:
            filtered_urls = filtered_urls[: args.limit]

        failed_pairs: dict[tuple[str, str], dict] | None = None
        if args.only_failed is not None:
            failed_path: Path = args.only_failed
            if not failed_path.is_absolute():
                failed_path = Path.cwd() / failed_path
            failed_pairs = load_failed_pairs(failed_path)

        attempt_plan = build_attempt_plan(
            selected_providers=selected_providers,
            selected_urls=filtered_urls,
            failed_pairs=failed_pairs,
        )

        # Preserve unique URLs referenced by the final attempt plan.
        planned_url_ids = {u["id"] for _, u in attempt_plan}
        selected_urls = [u for u in filtered_urls if u["id"] in planned_url_ids]

        is_filtered = any(
            [
                args.providers is not None,
                args.tier is not None,
                args.url is not None,
                args.only_failed is not None,
                args.limit is not None,
            ]
        )
        output_path = resolve_output_path(
            output_arg=args.output,
            is_filtered=is_filtered,
            write_results=args.write_results,
            run_id=run_id,
        )

        save_raw_dir: Path | None = None
        if args.save_raw is not None:
            save_raw_dir = (
                args.save_raw if args.save_raw.is_absolute() else (Path.cwd() / args.save_raw)
            )
    except (OSError, json.JSONDecodeError, ValueError, KeyError) as exc:
        print(f"Validation error: {exc}", file=sys.stderr)
        return 1

    if args.dry_run:
        _print_dry_run_report(
            selected_providers=selected_providers,
            all_urls=all_urls,
            selected_urls=selected_urls,
            attempt_plan=attempt_plan,
            pricing_rules=pricing_rules,
            output_path=output_path,
            failed_pairs=failed_pairs,
            save_raw_dir=save_raw_dir,
        )
        return 0

    if not attempt_plan:
        print("No attempts matched the requested filters; nothing executed.")
        return 0

    active_providers = [
        p for p in selected_providers if any(prov == p for prov, _ in attempt_plan)
    ]

    # Live run requires credentials for all active providers before making API calls.
    missing_by_provider: dict[str, list[str]] = {}
    for provider_name in active_providers:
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
            attempt_plan=attempt_plan,
            pricing_rules=pricing_rules,
            concurrency=args.concurrency,
            per_provider_concurrency=args.per_provider_concurrency,
            run_id=run_id,
            save_raw_dir=save_raw_dir,
        )
    )
    payload = build_results_payload(
        selected_providers=active_providers,
        selected_urls=selected_urls,
        run_records=run_records,
        pricing_rules=pricing_rules,
        run_id=run_id,
        timestamp_utc=timestamp_utc,
    )

    output_path.parent.mkdir(parents=True, exist_ok=True)
    with output_path.open("w", encoding="utf-8", newline="\n") as fh:
        json.dump(payload, fh, indent=2)
        fh.write("\n")

    raw_note = f" (raw artifacts saved to {save_raw_dir / run_id})" if save_raw_dir else ""
    print(
        f"Benchmark complete: wrote {len(run_records)} run records across "
        f"{len(active_providers)} providers to {output_path}{raw_note}"
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
