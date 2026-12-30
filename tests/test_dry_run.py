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


def _make_staged_provider_file(
    tmp_path: Path,
    provider: str,
    urls: list[dict],
    pricing_rules: dict,
    *,
    git_sha: str = "0123456789abcdef0123456789abcdef01234567",
    harness_version: str = "0.2.0",
    reported_credits_override: float | None = None,
    credits_charged_override: float | None = None,
    drop_url_id: str | None = None,
    duplicate_url_id: str | None = None,
    extra_field: tuple[str, str] | None = None,
) -> Path:
    uses_credits = provider in {"firecrawl", "scraperapi", "scrapedo", "zenrows"}
    records: list[dict] = []
    for entry in urls:
        if entry["id"] == drop_url_id:
            continue
        reported = (
            reported_credits_override
            if reported_credits_override is not None
            else (1.0 if uses_credits else None)
        )
        charged = (
            credits_charged_override
            if credits_charged_override is not None
            else reported
        )
        rec: dict = {
            "provider": provider,
            "url_id": entry["id"],
            "tier": entry["tier"],
            "mode_used": "plain_http",
            "http_status": 200,
            "status": "clean",
            "clean": True,
            "block_reason": None,
            "latency_ms": 1200.0,
            "content_bytes": 5000,
            "word_count": entry["min_word_count"] + 50,
            "matched_markers": [entry["expected_markers"][0]],
            "billed": True,
            "credits_charged": charged,
            "reported_credits": reported,
            "cost_usd": 0.001,
            "error": None,
            "started_at_utc": "2026-12-30T21:10:00Z",
            "finished_at_utc": "2026-12-30T21:10:01Z",
        }
        if extra_field is not None:
            rec[extra_field[0]] = extra_field[1]
        records.append(rec)
        if entry["id"] == duplicate_url_id:
            records.append(dict(rec))

    payload = build_results_payload(
        selected_providers=[provider],
        selected_urls=urls,
        run_records=records,
        pricing_rules=pricing_rules,
        run_id=f"20261230T21100{list(ADAPTER_REGISTRY.keys()).index(provider)}Z",
        timestamp_utc="2026-12-30T21:10:05Z",
        git_sha=git_sha,
    )
    payload["harness_version"] = harness_version
    out = tmp_path / f"diagnostic_run2_{provider}.json"
    out.write_text(json.dumps(payload, indent=2), encoding="utf-8")
    return out


def test_assemble_run_happy_path_ordering_and_validation_guards(
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
) -> None:
    from harness.assemble_run import (
        EXPECTED_PROVIDERS,
        assemble_run,
        main as assemble_main,
        scan_payload_for_leaks,
    )
    from harness.run import DEFAULT_URLS_PATH

    urls = json.loads(DEFAULT_URLS_PATH.read_text(encoding="utf-8"))["urls"]
    pricing_rules = json.loads(DEFAULT_PRICING_PATH.read_text(encoding="utf-8"))
    sha = "abcdef0123456789abcdef0123456789abcdef01"

    staged_dir = tmp_path / "staged"
    staged_dir.mkdir()
    files = [
        _make_staged_provider_file(staged_dir, p, urls, pricing_rules, git_sha=sha)
        for p in reversed(EXPECTED_PROVIDERS)
    ]

    output_path = tmp_path / "assembled.json"
    rc = assemble_main(
        ["--inputs", str(staged_dir / "diagnostic_run2_*.json"), "--output", str(output_path)]
    )
    out = capsys.readouterr().out
    assert rc == 0
    assert "ASSEMBLE_OK" in out

    assembled = json.loads(output_path.read_text(encoding="utf-8"))
    assert assembled["harness_version"] == "0.2.0"
    assert assembled["git_sha"] == sha
    assert assembled["pricing_basis"] == "entry_paid_plan_with_reported_credits"
    assert assembled["url_count"] == 25
    assert len(assembled["providers"]) == 6
    assert len(assembled["runs"]) == 150
    assert [p["provider_id"] for p in assembled["providers"]] == list(EXPECTED_PROVIDERS)
    # URL-major, provider-minor deterministic ordering.
    expected_order = [(u["id"], p) for u in urls for p in EXPECTED_PROVIDERS]
    actual_order = [(r["url_id"], r["provider"]) for r in assembled["runs"]]
    assert actual_order == expected_order
    assert scan_payload_for_leaks(assembled) == []

    # Reject missing provider.
    with pytest.raises(ValueError, match="Missing required provider"):
        assemble_run(input_paths=files[:-1], output_path=tmp_path / "bad1.json")

    # Reject mismatched git_sha.
    bad_sha_dir = tmp_path / "bad_sha"
    bad_sha_dir.mkdir()
    bad_sha_files = [
        _make_staged_provider_file(
            bad_sha_dir,
            p,
            urls,
            pricing_rules,
            git_sha=("1" * 40 if p == "apify" else sha),
        )
        for p in EXPECTED_PROVIDERS
    ]
    with pytest.raises(ValueError, match="Mismatched git_sha"):
        assemble_run(input_paths=bad_sha_files, output_path=tmp_path / "bad2.json")

    # Reject wrong harness_version.
    bad_ver_dir = tmp_path / "bad_ver"
    bad_ver_dir.mkdir()
    bad_ver_files = [
        _make_staged_provider_file(
            bad_ver_dir,
            p,
            urls,
            pricing_rules,
            git_sha=sha,
            harness_version=("0.1.0" if p == "zyte" else "0.2.0"),
        )
        for p in EXPECTED_PROVIDERS
    ]
    with pytest.raises(ValueError, match="harness_version"):
        assemble_run(input_paths=bad_ver_files, output_path=tmp_path / "bad3.json")

    # Reject missing URL record.
    missing_url_dir = tmp_path / "missing_url"
    missing_url_dir.mkdir()
    missing_url_files = [
        _make_staged_provider_file(
            missing_url_dir,
            p,
            urls,
            pricing_rules,
            git_sha=sha,
            drop_url_id=(urls[0]["id"] if p == "firecrawl" else None),
        )
        for p in EXPECTED_PROVIDERS
    ]
    with pytest.raises(ValueError, match="Missing \\(provider, url_id\\)"):
        assemble_run(input_paths=missing_url_files, output_path=tmp_path / "bad4.json")

    # Reject duplicate URL record.
    dup_dir = tmp_path / "dup_url"
    dup_dir.mkdir()
    dup_files = [
        _make_staged_provider_file(
            dup_dir,
            p,
            urls,
            pricing_rules,
            git_sha=sha,
            duplicate_url_id=(urls[0]["id"] if p == "zenrows" else None),
        )
        for p in EXPECTED_PROVIDERS
    ]
    with pytest.raises(ValueError, match="duplicate record"):
        assemble_run(input_paths=dup_files, output_path=tmp_path / "bad5.json")

    # Reject credit mismatch.
    credit_dir = tmp_path / "bad_credit"
    credit_dir.mkdir()
    credit_files = [
        _make_staged_provider_file(
            credit_dir,
            p,
            urls,
            pricing_rules,
            git_sha=sha,
            reported_credits_override=(40.0 if p == "scraperapi" else None),
            credits_charged_override=(25.0 if p == "scraperapi" else None),
        )
        for p in EXPECTED_PROVIDERS
    ]
    with pytest.raises(ValueError, match="credit discrepancy"):
        assemble_run(input_paths=credit_files, output_path=tmp_path / "bad6.json")

    # Reject raw HTML key and secret substring leaks.
    leak_key_dir = tmp_path / "leak_key"
    leak_key_dir.mkdir()
    leak_key_files = [
        _make_staged_provider_file(
            leak_key_dir,
            p,
            urls,
            pricing_rules,
            git_sha=sha,
            extra_field=(("raw_body", "hello") if p == "scrapedo" else None),
        )
        for p in EXPECTED_PROVIDERS
    ]
    with pytest.raises(ValueError, match="Leak scan failed"):
        assemble_run(input_paths=leak_key_files, output_path=tmp_path / "bad7.json")

    leak_secret_dir = tmp_path / "leak_secret"
    leak_secret_dir.mkdir()
    leak_secret_files = [
        _make_staged_provider_file(
            leak_secret_dir,
            p,
            urls,
            pricing_rules,
            git_sha=sha,
            extra_field=(("error", "Authorization: Bearer supersecret") if p == "firecrawl" else None),
        )
        for p in EXPECTED_PROVIDERS
    ]
    with pytest.raises(ValueError, match="Leak scan failed"):
        assemble_run(input_paths=leak_secret_files, output_path=tmp_path / "bad8.json")


def test_triage_raw_directory_classifies_all_buckets(
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
) -> None:
    from harness.assemble_run import main as assemble_main, triage_raw_directory

    raw_root = tmp_path / "debug" / "run2"

    def _write_raw(rel: str, payload: dict) -> None:
        target = raw_root / rel
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text(json.dumps(payload), encoding="utf-8")

    # Clean record (not flagged).
    _write_raw(
        "firecrawl/r1/firecrawl__t1_01_wikipedia.json",
        {
            "provider": "firecrawl",
            "url_id": "t1_01_wikipedia",
            "http_status": 200,
            "error": None,
            "reported_credits": 1.0,
            "validator_trace": {
                "status": "clean",
                "block_reason": None,
                "word_count": 800,
                "matched_markers": ["Web scraping"],
                "trace": {"min_word_count": 500, "block_signatures_matched": {}},
            },
        },
    )
    # Auto-clear 1: genuine active block signature + low word count.
    _write_raw(
        "apify/r1/apify__t4_06_walmart_category.json",
        {
            "provider": "apify",
            "url_id": "t4_06_walmart_category",
            "http_status": 200,
            "error": None,
            "reported_credits": None,
            "validator_trace": {
                "status": "soft_block",
                "block_reason": "block_signature:px-captcha",
                "word_count": 15,
                "matched_markers": [],
                "trace": {
                    "min_word_count": 200,
                    "block_signatures_matched": {
                        "tier1_text": [],
                        "tier1_dom": ["px-captcha"],
                        "tier2_triggered": [],
                    },
                },
            },
        },
    )
    # Auto-clear 2: genuine HTTP error with reported_credits == 0.
    _write_raw(
        "zenrows/r1/zenrows__t4_03_g2_category.json",
        {
            "provider": "zenrows",
            "url_id": "t4_03_g2_category",
            "http_status": 422,
            "error": None,
            "reported_credits": 0.0,
            "validator_trace": {
                "status": "hard_error",
                "block_reason": "http_status:422",
                "word_count": 0,
                "matched_markers": [],
                "trace": {"min_word_count": 200, "block_signatures_matched": {}},
            },
        },
    )
    # Flagged 1: high word count + missing_expected_markers.
    _write_raw(
        "zyte/r1/zyte__t3_03_ikea_desks.json",
        {
            "provider": "zyte",
            "url_id": "t3_03_ikea_desks",
            "http_status": 200,
            "error": None,
            "reported_credits": None,
            "validator_trace": {
                "status": "soft_block",
                "block_reason": "missing_expected_markers",
                "word_count": 450,
                "matched_markers": [],
                "trace": {"min_word_count": 200, "block_signatures_matched": {}},
            },
        },
    )
    # Flagged 2: matched markers > 0 yet soft_block.
    _write_raw(
        "firecrawl/r1/firecrawl__t4_05_zillow_austin.json",
        {
            "provider": "firecrawl",
            "url_id": "t4_05_zillow_austin",
            "http_status": 200,
            "error": None,
            "reported_credits": 1.0,
            "validator_trace": {
                "status": "soft_block",
                "block_reason": "block_signature:datadome",
                "word_count": 300,
                "matched_markers": ["Austin"],
                "trace": {
                    "min_word_count": 200,
                    "block_signatures_matched": {
                        "tier1_text": [],
                        "tier1_dom": [],
                        "tier2_triggered": ["datadome"],
                    },
                },
            },
        },
    )
    # Flagged 3: near-threshold word count (0.5 * min <= words < min).
    _write_raw(
        "apify/r1/apify__t3_02_dell_monitors.json",
        {
            "provider": "apify",
            "url_id": "t3_02_dell_monitors",
            "http_status": 200,
            "error": None,
            "reported_credits": None,
            "validator_trace": {
                "status": "soft_block",
                "block_reason": "low_word_count",
                "word_count": 150,
                "matched_markers": [],
                "trace": {"min_word_count": 200, "block_signatures_matched": {}},
            },
        },
    )
    # Flagged 4: soft_block on new URL.
    _write_raw(
        "scrapedo/r1/scrapedo__t2_01_crates_serde.json",
        {
            "provider": "scrapedo",
            "url_id": "t2_01_crates_serde",
            "http_status": 200,
            "error": None,
            "reported_credits": 5.0,
            "validator_trace": {
                "status": "soft_block",
                "block_reason": "low_word_count",
                "word_count": 10,
                "matched_markers": [],
                "trace": {"min_word_count": 100, "block_signatures_matched": {}},
            },
        },
    )
    # Flagged 5: HTTP 200 missing reported_credits on credit-header provider.
    _write_raw(
        "scraperapi/r1/scraperapi__t1_01_wikipedia.json",
        {
            "provider": "scraperapi",
            "url_id": "t1_01_wikipedia",
            "http_status": 200,
            "error": None,
            "reported_credits": None,
            "validator_trace": {
                "status": "clean",
                "block_reason": None,
                "word_count": 800,
                "matched_markers": ["Web scraping"],
                "trace": {"min_word_count": 500, "block_signatures_matched": {}},
            },
        },
    )

    report = triage_raw_directory(raw_root)
    assert report["total_files"] == 8
    assert report["counts"] == {
        "clean": 1,
        "auto_clear_block": 1,
        "auto_clear_error": 1,
        "flagged": 5,
    }

    rc = assemble_main(["--triage-raw", str(raw_root)])
    out = capsys.readouterr().out
    assert rc == 0
    assert "flagged=5" in out
    assert "high_word_count_missing_expected_markers" in out
    assert "soft_block_with_matched_markers" in out
    assert "near_threshold_word_count" in out
    assert "new_url_soft_block" in out
    assert "http_200_missing_reported_credits" in out
