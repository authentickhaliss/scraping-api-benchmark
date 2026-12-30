"""Deterministic Run assembler, leak scanner, and automated raw-artifact triage."""

from __future__ import annotations

import argparse
from collections.abc import Sequence
from datetime import datetime, timezone
import glob
import json
import math
from pathlib import Path
import re
import sys

from harness import __version__
from harness.adapters import ADAPTER_REGISTRY
from harness.run import (
    DEFAULT_OUTPUT_PATH,
    DEFAULT_PRICING_PATH,
    DEFAULT_URLS_PATH,
    build_results_payload,
    validate_pricing_payload,
    validate_urls_payload,
)

EXPECTED_PROVIDERS: tuple[str, ...] = tuple(ADAPTER_REGISTRY.keys())
CREDIT_HEADER_PROVIDERS: frozenset[str] = frozenset({"scraperapi", "scrapedo", "zenrows"})
NEW_URL_IDS: frozenset[str] = frozenset(
    {
        "t1_05_postgres_docs",
        "t2_01_crates_serde",
        "t3_07_ebay_headphones",
    }
)

FORBIDDEN_KEYS: frozenset[str] = frozenset(
    {"raw_body", "html", "markdown", "body", "page_text"}
)
FORBIDDEN_SUBSTRINGS: tuple[str, ...] = (
    "<!doctype",
    "<html",
    "<body",
    "bearer ",
    "api_key=",
    "apikey=",
    "token=",
)
_HEX_SHA_RE = re.compile(r"^[0-9a-f]{40}$")


def _expand_input_paths(raw_inputs: Sequence[str]) -> list[Path]:
    """Expand explicit paths and glob patterns (needed on Windows PowerShell)."""
    expanded: list[Path] = []
    seen: set[Path] = set()
    for token in raw_inputs:
        if any(ch in token for ch in "*?["):
            matches = sorted(glob.glob(token))
            if not matches:
                raise ValueError(f"Input glob matched no files: {token}")
            candidates = [Path(m) for m in matches]
        else:
            candidates = [Path(token)]
        for path in candidates:
            resolved = path.resolve()
            if not path.is_file():
                raise ValueError(f"Input file does not exist: {path}")
            if resolved not in seen:
                seen.add(resolved)
                expanded.append(path)
    return expanded


def scan_payload_for_leaks(payload: object) -> list[str]:
    """Return a list of leak findings (forbidden raw-HTML keys/tags or secret patterns)."""
    findings: list[str] = []

    def _walk(node: object, path: str) -> None:
        if isinstance(node, dict):
            for key, value in node.items():
                key_lower = str(key).lower()
                if key_lower in FORBIDDEN_KEYS:
                    findings.append(f"forbidden key '{key}' at {path}")
                _walk(value, f"{path}.{key}")
        elif isinstance(node, list):
            for idx, item in enumerate(node):
                _walk(item, f"{path}[{idx}]")

    _walk(payload, "$")

    serialized_lower = json.dumps(payload).lower()
    for pattern in FORBIDDEN_SUBSTRINGS:
        if pattern in serialized_lower:
            findings.append(f"forbidden substring '{pattern}' detected in serialized payload")

    return findings


def _floats_equal(a: float, b: float, tol: float = 1e-6) -> bool:
    return math.isfinite(a) and math.isfinite(b) and abs(a - b) <= tol


def _validate_and_collect_staged(
    input_paths: Sequence[Path],
    all_urls: list[dict],
    expected_version: str,
) -> tuple[list[dict], str, str, str]:
    """Validate all 6 staged provider payloads and return ordered runs + provenance."""
    if not input_paths:
        raise ValueError("At least one input file is required.")

    expected_url_tiers = {entry["id"]: entry["tier"] for entry in all_urls}
    expected_url_ids = set(expected_url_tiers.keys())
    expected_provider_set = set(EXPECTED_PROVIDERS)

    records_by_key: dict[tuple[str, str], dict] = {}
    seen_providers: set[str] = set()
    git_shas: set[str] = set()
    timestamps: list[str] = []
    run_ids: list[str] = []

    for path in input_paths:
        with path.open("r", encoding="utf-8") as fh:
            payload = json.load(fh)

        if not isinstance(payload, dict):
            raise ValueError(f"{path}: root must be a JSON object.")

        version = payload.get("harness_version")
        if version != expected_version:
            raise ValueError(
                f"{path}: harness_version '{version}' != expected '{expected_version}'."
            )

        sha = payload.get("git_sha")
        if not isinstance(sha, str) or not sha.strip():
            raise ValueError(f"{path}: missing or empty git_sha.")
        if not _HEX_SHA_RE.match(sha.strip()):
            raise ValueError(f"{path}: git_sha '{sha}' is not a valid 40-char lowercase hex SHA.")
        git_shas.add(sha.strip())

        ts = payload.get("timestamp_utc")
        if isinstance(ts, str) and ts.strip():
            timestamps.append(ts.strip())
        rid = payload.get("run_id")
        if isinstance(rid, str) and rid.strip():
            run_ids.append(rid.strip())

        runs = payload.get("runs")
        if not isinstance(runs, list) or not runs:
            raise ValueError(f"{path}: 'runs' must be a non-empty list.")

        file_providers: set[str] = set()
        for idx, rec in enumerate(runs):
            if not isinstance(rec, dict):
                raise ValueError(f"{path}: runs[{idx}] must be an object.")
            provider = rec.get("provider")
            url_id = rec.get("url_id")
            tier = rec.get("tier")
            if not isinstance(provider, str) or provider not in expected_provider_set:
                raise ValueError(f"{path}: runs[{idx}] has invalid provider '{provider}'.")
            if not isinstance(url_id, str) or url_id not in expected_url_ids:
                raise ValueError(f"{path}: runs[{idx}] has unknown url_id '{url_id}'.")
            if tier != expected_url_tiers[url_id]:
                raise ValueError(
                    f"{path}: runs[{idx}] tier '{tier}' mismatches urls.json "
                    f"'{expected_url_tiers[url_id]}' for {url_id}."
                )

            key = (provider, url_id)
            if key in records_by_key:
                raise ValueError(
                    f"{path}: duplicate record for provider='{provider}', url_id='{url_id}'."
                )

            reported = rec.get("reported_credits")
            charged = rec.get("credits_charged")
            if reported is not None:
                if (
                    isinstance(reported, bool)
                    or not isinstance(reported, (int, float))
                    or not math.isfinite(float(reported))
                ):
                    raise ValueError(
                        f"{path}: runs[{idx}] invalid reported_credits={reported!r}."
                    )
                if (
                    isinstance(charged, bool)
                    or not isinstance(charged, (int, float))
                    or not _floats_equal(float(charged), float(reported))
                ):
                    raise ValueError(
                        f"{path}: credit discrepancy for ({provider}, {url_id}): "
                        f"credits_charged={charged!r} != reported_credits={reported!r}."
                    )

            records_by_key[key] = rec
            file_providers.add(provider)

        overlap = seen_providers.intersection(file_providers)
        if overlap:
            raise ValueError(
                f"{path}: provider(s) already supplied by another input file: "
                f"{', '.join(sorted(overlap))}."
            )
        seen_providers.update(file_providers)

    if len(git_shas) != 1:
        raise ValueError(
            f"Mismatched git_sha values across staged files: {', '.join(sorted(git_shas))}."
        )
    common_git_sha = next(iter(git_shas))

    missing_providers = [p for p in EXPECTED_PROVIDERS if p not in seen_providers]
    if missing_providers:
        raise ValueError(f"Missing required provider(s): {', '.join(missing_providers)}.")

    extra_providers = sorted(seen_providers - expected_provider_set)
    if extra_providers:
        raise ValueError(f"Unexpected provider(s): {', '.join(extra_providers)}.")

    # Verify exact coverage: 6 providers x len(all_urls) URLs, zero missing.
    ordered_records: list[dict] = []
    missing_pairs: list[str] = []
    for url_entry in all_urls:
        uid = url_entry["id"]
        for provider_name in EXPECTED_PROVIDERS:
            rec = records_by_key.get((provider_name, uid))
            if rec is None:
                missing_pairs.append(f"{provider_name}:{uid}")
            else:
                ordered_records.append(rec)

    if missing_pairs:
        sample = ", ".join(missing_pairs[:10])
        suffix = f" (+{len(missing_pairs) - 10} more)" if len(missing_pairs) > 10 else ""
        raise ValueError(f"Missing (provider, url_id) records: {sample}{suffix}.")

    expected_total = len(EXPECTED_PROVIDERS) * len(all_urls)
    if len(ordered_records) != expected_total:
        raise ValueError(
            f"Expected exactly {expected_total} records, got {len(ordered_records)}."
        )

    now = datetime.now(timezone.utc)
    chosen_ts = max(timestamps) if timestamps else now.strftime("%Y-%m-%dT%H:%M:%SZ")
    chosen_rid = max(run_ids) if run_ids else now.strftime("%Y%m%dT%H%M%SZ")
    return ordered_records, common_git_sha, chosen_rid, chosen_ts


def assemble_run(
    *,
    input_paths: Sequence[Path],
    output_path: Path,
    urls_path: Path = DEFAULT_URLS_PATH,
    pricing_path: Path = DEFAULT_PRICING_PATH,
    expected_version: str = __version__,
    run_id: str | None = None,
    timestamp_utc: str | None = None,
) -> dict:
    """Validate, deterministically assemble, leak-scan, and write results.json."""
    with urls_path.open("r", encoding="utf-8") as fh:
        all_urls = validate_urls_payload(json.load(fh))
    with pricing_path.open("r", encoding="utf-8") as fh:
        pricing_rules = validate_pricing_payload(json.load(fh), list(EXPECTED_PROVIDERS))

    ordered_records, common_git_sha, derived_rid, derived_ts = _validate_and_collect_staged(
        input_paths=input_paths,
        all_urls=all_urls,
        expected_version=expected_version,
    )

    payload = build_results_payload(
        selected_providers=list(EXPECTED_PROVIDERS),
        selected_urls=all_urls,
        run_records=ordered_records,
        pricing_rules=pricing_rules,
        run_id=run_id or derived_rid,
        timestamp_utc=timestamp_utc or derived_ts,
        git_sha=common_git_sha,
    )
    # Stamp harness_version explicitly in case expected_version was checked.
    payload["harness_version"] = expected_version

    leaks = scan_payload_for_leaks(payload)
    if leaks:
        raise ValueError(f"Leak scan failed: {'; '.join(leaks)}")

    output_path.parent.mkdir(parents=True, exist_ok=True)
    with output_path.open("w", encoding="utf-8", newline="\n") as fh:
        json.dump(payload, fh, indent=2)
        fh.write("\n")

    return payload


def classify_raw_artifact(artifact: dict, file_path: Path) -> tuple[str, list[str], dict]:
    """Classify one --save-raw artifact into clean, auto_clear_block, auto_clear_error, or flagged."""
    vt = artifact.get("validator_trace") or {}
    trace = vt.get("trace") or {}
    matched_sigs = trace.get("block_signatures_matched") or {}

    provider = str(artifact.get("provider", ""))
    url_id = str(artifact.get("url_id", ""))
    status = str(vt.get("status", ""))
    block_reason = vt.get("block_reason")
    http_status = artifact.get("http_status")
    error = artifact.get("error")
    reported_credits = artifact.get("reported_credits")
    word_count = int(vt.get("word_count") or 0)
    min_word_count = int(trace.get("min_word_count") or 0)
    matched_markers = list(vt.get("matched_markers") or [])

    tier1_hits = list(matched_sigs.get("tier1_text") or []) + list(
        matched_sigs.get("tier1_dom") or []
    )
    tier2_triggered = list(matched_sigs.get("tier2_triggered") or [])
    has_active_block_sig = len(tier1_hits) > 0 or len(tier2_triggered) > 0

    summary = {
        "path": str(file_path),
        "provider": provider,
        "url_id": url_id,
        "status": status,
        "http_status": http_status,
        "block_reason": block_reason,
        "word_count": word_count,
        "min_word_count": min_word_count,
        "matched_markers": matched_markers,
        "reported_credits": reported_credits,
        "error": error,
        "block_signatures": tier1_hits + tier2_triggered,
    }

    flag_reasons: list[str] = []

    # Always flag HTTP 200 attempts missing reported_credits on credit-header providers.
    if (
        provider in CREDIT_HEADER_PROVIDERS
        and http_status == 200
        and reported_credits is None
    ):
        flag_reasons.append("http_200_missing_reported_credits")

    if status == "clean":
        if flag_reasons:
            return ("flagged", flag_reasons, summary)
        return ("clean", [], summary)

    # Non-clean manual-review triggers.
    if word_count >= min_word_count and block_reason == "missing_expected_markers":
        flag_reasons.append("high_word_count_missing_expected_markers")
    if len(matched_markers) > 0 and status == "soft_block":
        flag_reasons.append("soft_block_with_matched_markers")
    if 0.5 * min_word_count <= word_count < min_word_count:
        flag_reasons.append("near_threshold_word_count")
    if url_id in NEW_URL_IDS and status == "soft_block":
        flag_reasons.append("new_url_soft_block")

    if flag_reasons:
        return ("flagged", flag_reasons, summary)

    # Auto-clear bucket 1: genuine block (active Tier-1 or triggered Tier-2 AND word_count < min_word_count).
    if has_active_block_sig and word_count < min_word_count:
        return ("auto_clear_block", ["active_block_sig_and_low_word_count"], summary)

    # Auto-clear bucket 2: genuine provider/HTTP error (with error snippet or reported_credits == 0).
    has_zero_reported = (
        reported_credits is not None
        and not isinstance(reported_credits, bool)
        and float(reported_credits) == 0.0
    )
    is_http_error = http_status is None or (
        isinstance(http_status, int) and not isinstance(http_status, bool) and http_status >= 400
    )
    if is_http_error and (bool(error) or has_zero_reported):
        return ("auto_clear_error", ["http_or_provider_error"], summary)

    # Anything ambiguous defaults safely to manual review.
    return ("flagged", ["ambiguous_non_clean"], summary)


def triage_raw_directory(raw_dir: Path) -> dict:
    """Scan all --save-raw JSON files under raw_dir and bucket them."""
    if not raw_dir.exists() or not raw_dir.is_dir():
        raise ValueError(f"Triage directory does not exist: {raw_dir}")

    files = sorted(raw_dir.rglob("*.json"))
    if not files:
        raise ValueError(f"No raw JSON artifacts found under: {raw_dir}")

    buckets: dict[str, list[dict]] = {
        "clean": [],
        "auto_clear_block": [],
        "auto_clear_error": [],
        "flagged": [],
    }
    for path in files:
        with path.open("r", encoding="utf-8") as fh:
            artifact = json.load(fh)
        bucket, reasons, summary = classify_raw_artifact(artifact, path)
        entry = {**summary, "reasons": reasons}
        buckets[bucket].append(entry)

    return {
        "total_files": len(files),
        "counts": {key: len(val) for key, val in buckets.items()},
        "buckets": buckets,
    }


def _print_triage_report(report: dict) -> None:
    counts = report["counts"]
    print(
        f"Raw artifact triage ({report['total_files']} files): "
        f"clean={counts['clean']}, "
        f"auto_clear_block={counts['auto_clear_block']}, "
        f"auto_clear_error={counts['auto_clear_error']}, "
        f"flagged={counts['flagged']}"
    )
    flagged = report["buckets"]["flagged"]
    if not flagged:
        print("Flagged for manual review: 0")
        return
    print(f"Flagged for manual review ({len(flagged)}):")
    for item in flagged:
        print(
            f"  - [{', '.join(item['reasons'])}] {item['provider']} / {item['url_id']} "
            f"(status={item['status']}, http={item['http_status']}, "
            f"words={item['word_count']}/{item['min_word_count']}, "
            f"markers={item['matched_markers']}, reason={item['block_reason']}, "
            f"reported_credits={item['reported_credits']}) -> {item['path']}"
        )


def _print_provider_table(payload: dict) -> None:
    print(
        f"Assembled run_id={payload['run_id']} harness_version={payload['harness_version']} "
        f"git_sha={payload['git_sha']} url_count={payload['url_count']} "
        f"total_records={len(payload['runs'])}"
    )
    for prov in payload["providers"]:
        pid = prov["provider_id"]
        prov_runs = [r for r in payload["runs"] if r["provider"] == pid]
        rep_vals = [r["reported_credits"] for r in prov_runs if r.get("reported_credits") is not None]
        chg_vals = [r["credits_charged"] for r in prov_runs if r.get("credits_charged") is not None]
        rep_str = f"{sum(rep_vals):g}" if rep_vals else "n/a"
        chg_str = f"{sum(chg_vals):g}" if chg_vals else "n/a"
        print(
            f"  - {pid:10s} clean={prov['clean_count']:2d}/{prov['total_attempts']:2d} "
            f"({prov['success_rate_pct']:5.1f}%) soft={prov['soft_block_count']:2d} "
            f"hard={prov['hard_error_count']:2d} p50={prov['p50_latency_ms']}ms "
            f"p95={prov['p95_latency_ms']}ms reported_cr={rep_str} charged_cr={chg_str} "
            f"cost=${prov['total_cost_usd']:.6f} $/1k=${prov['effective_cost_per_1k_clean_usd']}"
        )


def build_arg_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        description="Assemble staged per-provider benchmark runs and triage --save-raw artifacts."
    )
    parser.add_argument(
        "--inputs",
        nargs="+",
        default=None,
        help="Staged per-provider JSON files or glob pattern(s).",
    )
    parser.add_argument(
        "--output",
        type=Path,
        default=DEFAULT_OUTPUT_PATH,
        help="Destination path for assembled results.json (default: results/results.json).",
    )
    parser.add_argument(
        "--triage-raw",
        type=Path,
        default=None,
        help="Directory containing --save-raw JSON artifacts to triage.",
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
        "--expected-version",
        type=str,
        default=__version__,
        help=f"Expected harness_version across staged files (default: {__version__}).",
    )
    parser.add_argument(
        "--run-id",
        type=str,
        default=None,
        help="Override assembled run_id (default: max run_id across inputs).",
    )
    parser.add_argument(
        "--timestamp-utc",
        type=str,
        default=None,
        help="Override assembled timestamp_utc (default: max timestamp_utc across inputs).",
    )
    return parser


def main(argv: Sequence[str] | None = None) -> int:
    parser = build_arg_parser()
    args = parser.parse_args(argv)

    if args.inputs is None and args.triage_raw is None:
        parser.error("Provide --triage-raw <dir> and/or --inputs <files...>.")

    try:
        if args.triage_raw is not None:
            triage_report = triage_raw_directory(args.triage_raw)
            _print_triage_report(triage_report)

        if args.inputs is not None:
            input_paths = _expand_input_paths(args.inputs)
            payload = assemble_run(
                input_paths=input_paths,
                output_path=args.output,
                urls_path=args.urls_file,
                pricing_path=args.pricing_file,
                expected_version=args.expected_version,
                run_id=args.run_id,
                timestamp_utc=args.timestamp_utc,
            )
            _print_provider_table(payload)
            print(f"ASSEMBLE_OK -> {args.output}")
    except (OSError, json.JSONDecodeError, ValueError, KeyError) as exc:
        print(f"Assemble error: {exc}", file=sys.stderr)
        return 1

    return 0


if __name__ == "__main__":
    raise SystemExit(main())
