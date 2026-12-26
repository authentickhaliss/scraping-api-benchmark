"""Offline unit tests for harness.run --dry-run and metadata-only serialization."""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from harness.adapters import ADAPTER_REGISTRY, AdapterResult
from harness.adapters.base import sanitize_error_message
from harness.detector import evaluate_response
from harness.pricing import calculate_attempt_cost
from harness.run import (
    DEFAULT_PRICING_PATH,
    build_results_payload,
    build_run_record,
    main,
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
