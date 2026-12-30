"""Offline unit tests for harness.run --dry-run and metadata-only serialization."""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from harness.adapters import ADAPTER_REGISTRY, AdapterResult
from harness.adapters.base import extract_cost_headers, sanitize_error_message
from harness.detector import evaluate_response, evaluate_response_with_trace
from harness.pricing import calculate_attempt_cost
from harness.run import (
    DEFAULT_OUTPUT_PATH,
    DEFAULT_PRICING_PATH,
    REPO_ROOT,
    build_results_payload,
    build_run_record,
    main,
    resolve_output_path,
    write_raw_diagnostic_artifact,
)

ALL_ENV_VARS = (
    "FIRECRAWL_API_KEY",
    "SCRAPERAPI_API_KEY",
    "APIFY_API_TOKEN",
    "ZYTE_API_KEY",
    "SCRAPEDO_API_KEY",
    "ZENROWS_API_KEY",
)


def test_dry_run_exits_zero_with_missing_env_vars_and_validates_all_providers(
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    for var in ALL_ENV_VARS:
        monkeypatch.delenv(var, raising=False)

    exit_code = main(["--limit", "1", "--dry-run"], use_dotenv=False)
    captured = capsys.readouterr()

    assert exit_code == 0
    assert "DRY_RUN_OK" in captured.out
    assert "selected_urls=1" in captured.out
    assert "scraperapi" in ADAPTER_REGISTRY
    assert "scrapedo" in ADAPTER_REGISTRY
    assert "zenrows" in ADAPTER_REGISTRY
    assert "scrapingbee" not in ADAPTER_REGISTRY
    assert "oxylabs" not in ADAPTER_REGISTRY
    for provider_name in ADAPTER_REGISTRY:
        assert provider_name in captured.out


def test_dry_run_fails_on_unknown_provider_or_invalid_urls_json(
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
) -> None:
    bad_provider_exit = main(
        ["--dry-run", "--providers", "nonexistent_vendor"],
        use_dotenv=False,
    )
    assert bad_provider_exit != 0

    broken_urls = tmp_path / "broken_urls.json"
    broken_urls.write_text(
        json.dumps({"urls": [{"id": "missing_fields_only"}]}),
        encoding="utf-8",
    )
    bad_urls_exit = main(
        ["--dry-run", "--urls-file", str(broken_urls)],
        use_dotenv=False,
    )
    err_output = capsys.readouterr().err
    assert bad_urls_exit != 0
    assert "Validation error" in err_output


def test_serialized_results_strip_all_raw_html_and_secrets() -> None:
    pricing_rules = json.loads(DEFAULT_PRICING_PATH.read_text(encoding="utf-8"))
    url_entry = {
        "id": "t1_01_sample",
        "url": "https://example.com/article",
        "tier": "tier_1_static",
        "robots_checked_date": "2026-12-22",
        "expected_markers": ["Benchmark Article"],
        "min_word_count": 5,
    }
    raw_secret_html = (
        "<html><body><h1>Benchmark Article</h1>"
        "<p>UNIQUE_NEVER_PERSIST_HTML_PAYLOAD extra words here today.</p></body></html>"
    )
    adapter_result = AdapterResult(
        provider="firecrawl",
        url_id=url_entry["id"],
        tier=url_entry["tier"],
        http_status=200,
        latency_ms=412.5,
        content_bytes=len(raw_secret_html.encode("utf-8")),
        raw_body=raw_secret_html,
        mode_used="plain_http",
    )
    evaluation = evaluate_response(
        body=adapter_result.raw_body,
        http_status=adapter_result.http_status,
        url_entry=url_entry,
    )
    cost_info = calculate_attempt_cost(
        provider="firecrawl",
        mode=adapter_result.mode_used,
        http_status=adapter_result.http_status,
        clean=evaluation["clean"],
        pricing_rules=pricing_rules,
        tier=url_entry["tier"],
    )
    record = build_run_record(adapter_result, evaluation, cost_info)
    payload = build_results_payload(
        selected_providers=["firecrawl"],
        selected_urls=[url_entry],
        run_records=[record],
        pricing_rules=pricing_rules,
        run_id="test-run-01",
        timestamp_utc="2026-12-22T20:00:00Z",
    )
    serialized = json.dumps(payload)

    assert "git_sha" in payload
    assert payload["pricing_basis"] == "entry_paid_plan_with_reported_credits"
    assert payload["harness_version"] == "0.2.0"

    forbidden_keys = {"raw_body", "html", "markdown", "body", "page_text"}
    assert forbidden_keys.isdisjoint(record.keys())
    assert "UNIQUE_NEVER_PERSIST_HTML_PAYLOAD" not in serialized

    redacted = sanitize_error_message(
        "GET https://api.zenrows.com/v1/?apikey=SUPER_SECRET_123&url=https://example.com failed",
        secrets=("SUPER_SECRET_123",),
    )
    assert "SUPER_SECRET_123" not in redacted
    assert "[REDACTED]" in redacted

    redacted_sa = sanitize_error_message(
        "GET https://api.scraperapi.com?api_key=SA_SECRET_789&url=https://example.com failed",
        secrets=("SA_SECRET_789",),
    )
    assert "SA_SECRET_789" not in redacted_sa
    assert "[REDACTED]" in redacted_sa

    redacted_sd = sanitize_error_message(
        "GET https://api.scrape.do/?token=SD_SECRET_456&url=https://example.com failed",
        secrets=("SD_SECRET_456",),
    )
    assert "SD_SECRET_456" not in redacted_sd
    assert "[REDACTED]" in redacted_sd


def test_dry_run_prints_modeled_credits_usd_timeouts_and_redacts_secrets(
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    secret_values = {
        "FIRECRAWL_API_KEY": "fc-live-secret-111",
        "SCRAPERAPI_API_KEY": "sa-live-secret-222",
        "APIFY_API_TOKEN": "apify-live-secret-333",
        "ZYTE_API_KEY": "zyte-live-secret-444",
        "SCRAPEDO_API_KEY": "sd-live-secret-555",
        "ZENROWS_API_KEY": "zr-live-secret-666",
    }
    for var, val in secret_values.items():
        monkeypatch.setenv(var, val)

    exit_code = main(["--limit", "2", "--dry-run"], use_dotenv=False)
    captured = capsys.readouterr()

    assert exit_code == 0
    assert "DRY_RUN_OK" in captured.out
    assert "modeled_credits=" in captured.out
    assert "modeled_usd=$" in captured.out
    assert "timeout=180s" in captured.out
    assert "retry=3x(1.5, 3.0)s(httpx.ConnectError)" in captured.out
    assert "[REDACTED]" in captured.out
    for secret in secret_values.values():
        assert secret not in captured.out
        assert secret not in captured.err


def test_filtered_diagnostic_cli_and_file_clobber_guard(
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
) -> None:
    sample_results = tmp_path / "prior_results.json"
    sample_results.write_text(
        json.dumps(
            {
                "runs": [
                    {
                        "provider": "scraperapi",
                        "url_id": "t4_06_walmart_category",
                        "clean": False,
                        "status": "soft_block",
                        "block_reason": "block_signature:px-captcha",
                        "reported_credits": 15.0,
                    },
                    {
                        "provider": "scraperapi",
                        "url_id": "t1_01_wikipedia",
                        "clean": True,
                        "status": "clean",
                        "block_reason": None,
                        "reported_credits": 1.0,
                    },
                ]
            }
        ),
        encoding="utf-8",
    )

    # Filtered --provider + --only-failed defaults to results/diagnostic_<timestamp>.json
    rc = main(
        [
            "--dry-run",
            "--provider",
            "scraperapi",
            "--tier",
            "t4",
            "--url",
            "t4_06_walmart_category",
            "--only-failed",
            str(sample_results),
        ],
        use_dotenv=False,
    )
    out = capsys.readouterr().out
    assert rc == 0
    assert "planned_attempts=1" in out
    assert "diagnostic_" in out
    assert "prior_reported_credits=15" in out
    assert "DRY_RUN_OK" in out

    # Guard 1: filtered run trying to write results/results.json without --write-results fails
    rc_blocked = main(
        [
            "--dry-run",
            "--provider",
            "scraperapi",
            "--output",
            str(DEFAULT_OUTPUT_PATH),
        ],
        use_dotenv=False,
    )
    err_blocked = capsys.readouterr().err
    assert rc_blocked != 0
    assert "results/results.json" in err_blocked

    # Guard 2: --write-results without explicit --output fails
    rc_missing_out = main(
        ["--dry-run", "--provider", "scraperapi", "--write-results"],
        use_dotenv=False,
    )
    err_missing_out = capsys.readouterr().err
    assert rc_missing_out != 0
    assert "--write-results requires --output" in err_missing_out

    # Guard 3: explicit --write-results + explicit --output is allowed
    resolved = resolve_output_path(
        output_arg=DEFAULT_OUTPUT_PATH,
        is_filtered=True,
        write_results=True,
        run_id="20261230T000000Z",
    )
    assert resolved.resolve() == DEFAULT_OUTPUT_PATH.resolve()

    # Guard 4: filtered run with custom --output overrides diagnostic filename cleanly
    custom_out = tmp_path / "custom_diag.json"
    resolved_custom = resolve_output_path(
        output_arg=custom_out,
        is_filtered=True,
        write_results=False,
        run_id="20261230T000000Z",
    )
    assert resolved_custom == custom_out


def test_save_raw_artifact_captures_cost_headers_redacted_spec_and_trace(
    tmp_path: Path,
) -> None:
    url_entry = {
        "id": "t4_06_walmart_category",
        "url": "https://www.walmart.com/browse/electronics/headphones/3944_133251_1095191",
        "tier": "tier_4_antibot",
        "robots_checked_date": "2026-12-22",
        "expected_markers": ["Headphones"],
        "min_word_count": 5,
    }
    html = "<html><head><title>Headphones</title></head><body><p>Headphones deal one two three four five</p></body></html>"
    headers = {
        "Content-Type": "text/html",
        "sa-credit-cost": "15",
        "X-Request-Credits": "25",
        "X-Request-Cost": "0.01",
        "Spb-cost": "5",
        "Spb-auto-cost": "25",
        "X-Key-Credits-Remaining": "950",
    }
    adapter_result = AdapterResult(
        provider="scraperapi",
        url_id=url_entry["id"],
        tier=url_entry["tier"],
        http_status=200,
        latency_ms=1234.5,
        content_bytes=len(html.encode("utf-8")),
        raw_body=html,
        mode_used="premium_proxy_with_js",
        reported_credits=15.0,
        response_headers=headers,
        request_spec={
            "method": "GET",
            "url": "https://api.scraperapi.com",
            "params": {"api_key": "[REDACTED]", "url": url_entry["url"], "render": "true", "premium": "true"},
            "timeout_seconds": 75.0,
        },
    )
    eval_trace = evaluate_response_with_trace(html, 200, url_entry)
    cost_info = {"billed": True, "credits_charged": 25.0, "cost_usd": 0.01225}

    out_path = write_raw_diagnostic_artifact(
        save_raw_dir=tmp_path / "debug",
        run_id="20261230T000000Z",
        adapter_result=adapter_result,
        evaluation_with_trace=eval_trace,
        cost_info=cost_info,
    )
    saved = json.loads(out_path.read_text(encoding="utf-8"))

    assert out_path.parent.parent.name == "debug"
    assert saved["request_spec"]["params"]["api_key"] == "[REDACTED]"
    assert saved["response_headers"] == headers
    assert set(saved["cost_headers"].keys()) == {
        "sa-credit-cost",
        "X-Request-Credits",
        "X-Request-Cost",
        "Spb-cost",
        "Spb-auto-cost",
        "X-Key-Credits-Remaining",
    }
    assert extract_cost_headers(headers) == saved["cost_headers"]
    assert saved["raw_body"] == html
    assert "Headphones" in saved["visible_text"]
    assert saved["validator_trace"]["trace"]["min_word_count"] == 5
    assert saved["validator_trace"]["trace"]["title"] == "Headphones"


def test_gitignore_blocks_debug_diagnostic_raw_and_env() -> None:
    gitignore = (REPO_ROOT / ".gitignore").read_text(encoding="utf-8").splitlines()
    for required in (".env", "debug/", "results/diagnostic_*.json", "results/*_raw_*.json"):
        assert required in gitignore
