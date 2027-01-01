"""Offline unit tests for harness.detector."""

from __future__ import annotations

from harness.detector import evaluate_response, evaluate_response_with_trace

SAMPLE_URL_ENTRY = {
    "id": "t1_sample_article",
    "url": "https://example.org/docs/async",
    "tier": "tier_1_static",
    "robots_checked_date": "2026-12-22",
    "expected_markers": ["Asynchronous I/O", "Event Loop"],
    "min_word_count": 20,
}


def test_clean_static_page_strips_script_and_style() -> None:
    filler = " ".join(f"word{i}" for i in range(25))
    html = f"""
    <html>
      <head>
        <style>body {{ color: black; }}</style>
        <script>const hiddenSecret = "ignored script tokens";</script>
      </head>
      <body>
        <h1>Asynchronous I/O Guide</h1>
        <p>The Event Loop coordinates tasks cleanly. {filler}</p>
      </body>
    </html>
    """
    result = evaluate_response(body=html, http_status=200, url_entry=SAMPLE_URL_ENTRY)

    assert result["status"] == "clean"
    assert result["clean"] is True
    assert result["block_reason"] is None
    assert result["word_count"] >= 20
    assert "Asynchronous I/O" in result["matched_markers"]
    assert "Event Loop" in result["matched_markers"]
    assert result["content_bytes"] > 0
    assert "raw_body" not in result
    assert "html" not in result


def test_cloudflare_http_200_soft_block() -> None:
    cf_html = """
    <html>
      <head><title>Just a moment...</title></head>
      <body>
        <div class="cf-browser-verification">Checking your browser before accessing.</div>
      </body>
    </html>
    """
    result = evaluate_response(body=cf_html, http_status=200, url_entry=SAMPLE_URL_ENTRY)

    assert result["status"] == "soft_block"
    assert result["clean"] is False
    assert result["block_reason"] == "block_signature:just a moment..."


def test_block_signature_overrides_matching_expected_marker_and_word_count() -> None:
    filler = " ".join(f"content{i}" for i in range(40))
    mixed_html = f"""
    <html>
      <body>
        <h1>Asynchronous I/O Documentation</h1>
        <p>Event Loop overview: {filler}</p>
        <div class="g-recaptcha" data-sitekey="stub">Please verify you are a human</div>
      </body>
    </html>
    """
    result = evaluate_response(body=mixed_html, http_status=200, url_entry=SAMPLE_URL_ENTRY)

    assert result["status"] == "soft_block"
    assert result["clean"] is False
    assert result["block_reason"] is not None
    assert result["block_reason"].startswith("block_signature:")
    assert "Asynchronous I/O" in result["matched_markers"]


def test_low_word_count_empty_spa_shell() -> None:
    script_payload = " ".join(f"bundleToken{i}" for i in range(100))
    spa_shell = f"""
    <html>
      <body>
        <div id="root">Loading...</div>
        <script>{script_payload} Asynchronous I/O Event Loop</script>
      </body>
    </html>
    """
    result = evaluate_response(body=spa_shell, http_status=200, url_entry=SAMPLE_URL_ENTRY)

    assert result["status"] == "soft_block"
    assert result["clean"] is False
    assert result["block_reason"] == "low_word_count"
    assert result["word_count"] == 1


def test_missing_expected_markers() -> None:
    filler = " ".join(f"unrelated{i}" for i in range(30))
    html = f"<html><body><p>Generic placeholder page {filler}</p></body></html>"
    result = evaluate_response(body=html, http_status=200, url_entry=SAMPLE_URL_ENTRY)

    assert result["status"] == "soft_block"
    assert result["clean"] is False
    assert result["block_reason"] == "missing_expected_markers"
    assert result["matched_markers"] == []


def test_hard_error_on_http_403_and_timeout() -> None:
    forbidden = evaluate_response(
        body="<html><body>Forbidden</body></html>",
        http_status=403,
        url_entry=SAMPLE_URL_ENTRY,
    )
    assert forbidden["status"] == "hard_error"
    assert forbidden["clean"] is False
    assert forbidden["block_reason"] == "http_status:403"

    timed_out = evaluate_response(
        body="",
        http_status=None,
        url_entry=SAMPLE_URL_ENTRY,
        error="timeout:ReadTimeout",
    )
    assert timed_out["status"] == "hard_error"
    assert timed_out["clean"] is False
    assert timed_out["block_reason"] == "error:timeout:ReadTimeout"


def test_dormant_hcaptcha_script_on_full_page_is_clean() -> None:
    filler = " ".join(f"paragraph{i}" for i in range(520))
    html = f"""
    <html>
      <head>
        <title>Asynchronous I/O Reference</title>
        <script>window.extConfirmEdit = "hcaptcha";</script>
      </head>
      <body>
        <h1>Asynchronous I/O</h1>
        <p>Event Loop guide with full content: {filler}</p>
      </body>
    </html>
    """
    result = evaluate_response(body=html, http_status=200, url_entry=SAMPLE_URL_ENTRY)

    assert result["status"] == "clean"
    assert result["clean"] is True
    assert result["block_reason"] is None
    assert result["word_count"] >= 500
    assert "Asynchronous I/O" in result["matched_markers"]


def test_short_page_with_embeddable_block_token_is_soft_block() -> None:
    filler = " ".join(f"word{i}" for i in range(25))
    hcaptcha_html = (
        f"<html><body><p>Asynchronous I/O {filler} hcaptcha challenge</p></body></html>"
    )
    res_hcaptcha = evaluate_response(
        body=hcaptcha_html,
        http_status=200,
        url_entry=SAMPLE_URL_ENTRY,
    )
    assert res_hcaptcha["status"] == "soft_block"
    assert res_hcaptcha["clean"] is False
    assert res_hcaptcha["block_reason"] == "block_signature:hcaptcha"

    denied_html = (
        f"<html><body><p>Asynchronous I/O {filler} Access Denied</p></body></html>"
    )
    res_denied = evaluate_response(
        body=denied_html,
        http_status=200,
        url_entry=SAMPLE_URL_ENTRY,
    )
    assert res_denied["status"] == "soft_block"
    assert res_denied["clean"] is False
    assert res_denied["block_reason"] == "block_signature:access denied"


def test_firecrawl_v2_inner_403_status_layer_and_410_unbilled(monkeypatch) -> None:
    import asyncio
    import json
    from pathlib import Path

    import httpx

    from harness.adapters.firecrawl import FirecrawlAdapter
    from harness.pricing import calculate_attempt_cost

    monkeypatch.setenv("FIRECRAWL_API_KEY", "fc-test-placeholder")
    captured_requests: list[tuple[str, dict]] = []

    def handler(request: httpx.Request) -> httpx.Response:
        captured_requests.append((str(request.url), json.loads(request.content.decode("utf-8"))))
        return httpx.Response(
            status_code=200,
            json={
                "success": True,
                "data": {
                    "html": "<html><body>Forbidden</body></html>",
                    "metadata": {"statusCode": 403},
                },
            },
        )

    adapter = FirecrawlAdapter()
    tier4_entry = {
        "id": "t4_mock_target",
        "url": "https://example.org/protected",
        "tier": "tier_4_antibot",
        "robots_checked_date": "2026-12-22",
        "expected_markers": ["Expected Content"],
        "min_word_count": 20,
    }
    tier1_entry = {
        "id": "t1_mock_target",
        "url": "https://example.org/static",
        "tier": "tier_1_static",
        "robots_checked_date": "2026-12-22",
        "expected_markers": ["Expected Content"],
        "min_word_count": 20,
    }

    async def _run() -> tuple:
        transport = httpx.MockTransport(handler)
        async with httpx.AsyncClient(transport=transport) as client:
            res_t4 = await adapter.fetch(client, tier4_entry)
            res_t1 = await adapter.fetch(client, tier1_entry)
            return (res_t4, res_t1)

    res_t4, res_t1 = asyncio.run(_run())

    assert len(captured_requests) == 2
    assert captured_requests[0][0] == "https://api.firecrawl.dev/v2/scrape"
    assert captured_requests[0][1]["maxAge"] == 0
    assert captured_requests[0][1]["formats"] == ["rawHtml"]
    assert "proxy" not in captured_requests[0][1]
    assert captured_requests[1][0] == "https://api.firecrawl.dev/v2/scrape"
    assert captured_requests[1][1]["maxAge"] == 0
    assert "proxy" not in captured_requests[1][1]

    assert res_t4.http_status == 403
    assert res_t4.error is None
    assert res_t1.http_status == 403

    evaluation = evaluate_response(
        body=res_t4.raw_body,
        http_status=res_t4.http_status,
        url_entry=tier4_entry,
        error=res_t4.error,
    )
    assert evaluation["status"] == "hard_error"
    assert evaluation["clean"] is False

    pricing_path = Path(__file__).resolve().parents[1] / "harness" / "pricing_rules.json"
    pricing_rules = json.loads(pricing_path.read_text(encoding="utf-8"))

    cost_403 = calculate_attempt_cost(
        provider="firecrawl",
        mode=res_t4.mode_used,
        http_status=res_t4.http_status,
        clean=evaluation["clean"],
        pricing_rules=pricing_rules,
        tier=tier4_entry["tier"],
    )
    assert cost_403["billed"] is False
    assert cost_403["cost_usd"] == 0.0

    cost_410 = calculate_attempt_cost(
        provider="firecrawl",
        mode="plain_http",
        http_status=410,
        clean=False,
        pricing_rules=pricing_rules,
    )
    assert cost_410["billed"] is False
    assert cost_410["cost_usd"] == 0.0


def test_scrapedo_params_and_zenrows_timeout(monkeypatch) -> None:
    import asyncio
    import json
    from pathlib import Path

    import httpx

    from harness.adapters.scrapedo import SCRAPEDO_TIMEOUT_SECONDS, ScrapeDoAdapter
    from harness.adapters.zenrows import ZENROWS_TIMEOUT_SECONDS, ZenRowsAdapter

    monkeypatch.setenv("SCRAPEDO_API_KEY", "sd-test-secret")
    monkeypatch.setenv("ZENROWS_API_KEY", "zr-test-secret")

    sd_requests: list[httpx.Request] = []
    zr_requests: list[httpx.Request] = []

    def sd_handler(request: httpx.Request) -> httpx.Response:
        sd_requests.append(request)
        return httpx.Response(status_code=200, text="<html><body>ok</body></html>")

    def zr_handler(request: httpx.Request) -> httpx.Response:
        zr_requests.append(request)
        return httpx.Response(status_code=200, text="<html><body>ok</body></html>")

    tier3_entry = {
        "id": "t3_mock_target",
        "url": "https://example.org/product",
        "tier": "tier_3_ecommerce",
        "robots_checked_date": "2026-12-22",
        "expected_markers": ["ok"],
        "min_word_count": 1,
    }

    async def _run() -> None:
        async with httpx.AsyncClient(transport=httpx.MockTransport(sd_handler)) as sd_client:
            await ScrapeDoAdapter().fetch(sd_client, tier3_entry)
        async with httpx.AsyncClient(transport=httpx.MockTransport(zr_handler)) as zr_client:
            await ZenRowsAdapter().fetch(zr_client, tier3_entry)

    asyncio.run(_run())

    assert SCRAPEDO_TIMEOUT_SECONDS == 180.0
    assert len(sd_requests) == 1
    req = sd_requests[0]
    assert str(req.url).startswith("https://api.scrape.do/")
    assert req.url.params.get("token") == "sd-test-secret"
    assert req.url.params.get("render") == "true"
    assert req.url.params.get("super") == "true"
    assert req.extensions.get("timeout", {}).get("read") == 180.0

    assert ZENROWS_TIMEOUT_SECONDS == 180.0
    assert len(zr_requests) == 1
    timeout_ext = zr_requests[0].extensions.get("timeout", {})
    assert timeout_ext.get("read") == 180.0

    pricing_path = Path(__file__).resolve().parents[1] / "harness" / "pricing_rules.json"
    pricing_rules = json.loads(pricing_path.read_text(encoding="utf-8"))
    assert pricing_rules["last_updated_utc"] == "2027-01-01T00:00:00Z"
    assert len(pricing_rules["providers"]) == 6
    assert all(
        cfg["verified_by_human"] is True
        for cfg in pricing_rules["providers"].values()
    )
    for cfg in pricing_rules["providers"].values():
        src_map = cfg.get("credit_multipliers_source")
        if src_map is not None:
            assert all(v in {"measured", "vendor-published"} for v in src_map.values())


def test_reported_credits_headers_and_scraperapi_tier4_params(monkeypatch) -> None:
    import asyncio
    import json
    from pathlib import Path

    import httpx
    import pytest

    from harness.adapters.base import parse_credit_header
    from harness.adapters.scraperapi import SCRAPERAPI_TIMEOUT_SECONDS, ScraperAPIAdapter
    from harness.adapters.scrapedo import ScrapeDoAdapter
    from harness.adapters.zenrows import ZenRowsAdapter
    from harness.pricing import calculate_attempt_cost
    from harness.run import build_run_record

    assert parse_credit_header("25") == pytest.approx(25.0)
    assert parse_credit_header(" 1.5 ") == pytest.approx(1.5)
    assert parse_credit_header("") is None
    assert parse_credit_header(None) is None
    assert parse_credit_header("not-a-number") is None
    assert parse_credit_header("nan") is None
    assert parse_credit_header("inf") is None

    monkeypatch.setenv("SCRAPERAPI_API_KEY", "sa-test-secret")
    monkeypatch.setenv("ZENROWS_API_KEY", "zr-test-secret")
    monkeypatch.setenv("SCRAPEDO_API_KEY", "sd-test-secret")

    sa_requests: list[httpx.Request] = []

    def sa_handler(request: httpx.Request) -> httpx.Response:
        sa_requests.append(request)
        return httpx.Response(
            status_code=200,
            headers={"sa-credit-cost": "25", "Sa-Status-Code": "200"},
            text="<html><body>ok</body></html>",
        )

    def zr_handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(
            status_code=200,
            headers={"X-Request-Credits": "25"},
            text="<html><body>ok</body></html>",
        )

    def sd_handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(
            status_code=200,
            headers={"Scrape.do-Request-Cost": "25"},
            text="<html><body>ok</body></html>",
        )

    tier4_entry = {
        "id": "t4_mock_target",
        "url": "https://example.org/antibot",
        "tier": "tier_4_antibot",
        "robots_checked_date": "2026-12-22",
        "expected_markers": ["ok"],
        "min_word_count": 1,
    }

    async def _run() -> tuple:
        async with httpx.AsyncClient(transport=httpx.MockTransport(sa_handler)) as c1:
            sa_res = await ScraperAPIAdapter().fetch(c1, tier4_entry)
        async with httpx.AsyncClient(transport=httpx.MockTransport(zr_handler)) as c2:
            zr_res = await ZenRowsAdapter().fetch(c2, tier4_entry)
        async with httpx.AsyncClient(transport=httpx.MockTransport(sd_handler)) as c3:
            sd_res = await ScrapeDoAdapter().fetch(c3, tier4_entry)
        return sa_res, zr_res, sd_res

    sa_res, zr_res, sd_res = asyncio.run(_run())

    assert len(sa_requests) == 1
    sa_req = sa_requests[0]
    assert sa_req.url.params.get("render") == "true"
    assert sa_req.url.params.get("premium") == "true"
    assert "ultra_premium" not in sa_req.url.params
    assert sa_req.extensions.get("timeout", {}).get("read") == SCRAPERAPI_TIMEOUT_SECONDS
    assert sa_res.mode_used == "premium_proxy_with_js"
    assert sa_res.reported_credits == pytest.approx(25.0)
    assert zr_res.reported_credits == pytest.approx(25.0)
    assert sd_res.mode_used == "premium_proxy_with_js"
    assert sd_res.reported_credits == pytest.approx(25.0)

    pricing_path = Path(__file__).resolve().parents[1] / "harness" / "pricing_rules.json"
    pricing_rules = json.loads(pricing_path.read_text(encoding="utf-8"))
    evaluation = evaluate_response(
        body=sa_res.raw_body,
        http_status=sa_res.http_status,
        url_entry=tier4_entry,
    )
    cost_info = calculate_attempt_cost(
        provider="scraperapi",
        mode=sa_res.mode_used,
        http_status=sa_res.http_status,
        clean=evaluation["clean"],
        pricing_rules=pricing_rules,
        tier=tier4_entry["tier"],
    )
    record = build_run_record(sa_res, evaluation, cost_info)
    assert record["reported_credits"] == pytest.approx(25.0)
    assert record["credits_charged"] == pytest.approx(25.0)


def test_apify_wait_60_and_single_fallback_poll(monkeypatch) -> None:
    import asyncio

    import httpx
    import pytest

    from harness.adapters.apify import APIFY_WAIT_TIMEOUT_SECONDS, ApifyAdapter

    monkeypatch.setenv("APIFY_API_TOKEN", "apify-test-token")
    assert APIFY_WAIT_TIMEOUT_SECONDS >= 75.0

    calls: list[httpx.Request] = []

    def polling_handler(request: httpx.Request) -> httpx.Response:
        calls.append(request)
        if request.method == "POST":
            return httpx.Response(
                status_code=201,
                json={
                    "data": {
                        "id": "run_abc123",
                        "status": "RUNNING",
                        "defaultDatasetId": None,
                        "usageTotalUsd": 0.0012,
                    }
                },
            )
        if "/v2/actor-runs/run_abc123" in str(request.url):
            return httpx.Response(
                status_code=200,
                json={
                    "data": {
                        "id": "run_abc123",
                        "status": "SUCCEEDED",
                        "defaultDatasetId": "ds_xyz789",
                        "usageTotalUsd": 0.0048,
                    }
                },
            )
        return httpx.Response(
            status_code=200,
            json=[
                {
                    "crawl": {"httpStatusCode": 200},
                    "html": "<html><body><h1>ok</h1></body></html>",
                }
            ],
        )

    tier1_entry = {
        "id": "t1_mock_apify",
        "url": "https://example.org/docs",
        "tier": "tier_1_static",
        "robots_checked_date": "2026-12-22",
        "expected_markers": ["ok"],
        "min_word_count": 1,
    }

    async def _run_polled() -> object:
        async with httpx.AsyncClient(transport=httpx.MockTransport(polling_handler)) as client:
            return await ApifyAdapter().fetch(client, tier1_entry)

    result = asyncio.run(_run_polled())

    assert len(calls) == 3
    post_req, poll_req, items_req = calls

    assert post_req.method == "POST"
    assert post_req.url.params.get("waitForFinish") == "60"
    assert post_req.extensions.get("timeout", {}).get("read") >= 75.0
    assert post_req.headers.get("Authorization") == "Bearer apify-test-token"

    assert poll_req.method == "GET"
    assert str(poll_req.url) == "https://api.apify.com/v2/actor-runs/run_abc123?waitForFinish=60"
    assert poll_req.headers.get("Authorization") == "Bearer apify-test-token"
    assert poll_req.extensions.get("timeout", {}).get("read") >= 75.0

    assert items_req.method == "GET"
    assert str(items_req.url).startswith("https://api.apify.com/v2/datasets/ds_xyz789/items")

    assert result.http_status == 200
    assert result.error is None
    assert result.direct_cost_usd == pytest.approx(0.0048)


def test_scrapedo_zyte_150s_timeout_apify_abort_and_error_snippets(
    monkeypatch,
) -> None:
    import asyncio
    import json
    from pathlib import Path

    import httpx
    import pytest

    from harness.adapters.apify import APIFY_ABORT_TIMEOUT_SECONDS, ApifyAdapter
    from harness.adapters.base import format_http_error
    from harness.adapters.scrapedo import SCRAPEDO_TIMEOUT_SECONDS, ScrapeDoAdapter
    from harness.adapters.zenrows import ZenRowsAdapter
    from harness.adapters.zyte import ZYTE_TIMEOUT_SECONDS, ZyteAdapter
    from harness.pricing import calculate_attempt_cost

    assert SCRAPEDO_TIMEOUT_SECONDS == 180.0
    assert ZYTE_TIMEOUT_SECONDS == 180.0
    assert APIFY_ABORT_TIMEOUT_SECONDS == 10.0

    pricing_path = Path(__file__).resolve().parents[1] / "harness" / "pricing_rules.json"
    pricing_rules = json.loads(pricing_path.read_text(encoding="utf-8"))

    # 1. Scrape.do 200 clean & 404 billed with Scrape.do-Request-Cost header.
    monkeypatch.setenv("SCRAPEDO_API_KEY", "sd-secret-xyz")
    sd_calls: list[httpx.Request] = []
    sd_statuses = [200, 404]

    def sd_handler(request: httpx.Request) -> httpx.Response:
        idx = len(sd_calls)
        sd_calls.append(request)
        status_code = sd_statuses[idx]
        filler = " ".join(f"gpu{i}" for i in range(40))
        return httpx.Response(
            status_code=status_code,
            headers={"Scrape.do-Request-Cost": "25"},
            text=f"<html><body><h1>Graphics Cards</h1><p>$499 {filler}</p></body></html>"
            if status_code == 200
            else "Not Found",
        )

    t3_entry = {
        "id": "t3_scrapedo_mock",
        "url": "https://example.org/gpus",
        "tier": "tier_3_ecommerce",
        "robots_checked_date": "2026-12-24",
        "expected_markers": ["Graphics Cards", "$"],
        "min_word_count": 20,
    }

    async def _run_sd() -> tuple:
        async with httpx.AsyncClient(
            transport=httpx.MockTransport(sd_handler)
        ) as client:
            adapter = ScrapeDoAdapter()
            r_200 = await adapter.fetch(client, t3_entry)
            r_404 = await adapter.fetch(client, t3_entry)
            return r_200, r_404

    res_200, res_404 = asyncio.run(_run_sd())
    assert sd_calls[0].extensions.get("timeout", {}).get("read") == 180.0
    assert res_200.http_status == 200
    assert res_200.reported_credits == pytest.approx(25.0)
    ev_200 = evaluate_response(res_200.raw_body, res_200.http_status, t3_entry)
    assert ev_200["clean"] is True
    cost_200 = calculate_attempt_cost(
        provider="scrapedo",
        mode=res_200.mode_used,
        http_status=res_200.http_status,
        clean=ev_200["clean"],
        pricing_rules=pricing_rules,
    )
    assert cost_200["billed"] is True
    assert cost_200["credits_charged"] == pytest.approx(25.0)
    assert res_404.http_status == 404
    assert res_404.error == "scrapedo_http_404: Not Found"

    # 2. Zyte 150s timeout verification.
    monkeypatch.setenv("ZYTE_API_KEY", "zyte-secret-xyz")
    zyte_calls: list[httpx.Request] = []

    def zyte_handler(request: httpx.Request) -> httpx.Response:
        zyte_calls.append(request)
        return httpx.Response(
            status_code=200,
            json={"statusCode": 200, "browserHtml": "<html><body><h1>Graphics Cards $1</h1></body></html>"},
        )

    async def _run_zyte() -> object:
        async with httpx.AsyncClient(transport=httpx.MockTransport(zyte_handler)) as client:
            return await ZyteAdapter().fetch(client, t3_entry)

    zyte_res = asyncio.run(_run_zyte())
    assert zyte_res.http_status == 200
    assert zyte_calls[0].extensions.get("timeout", {}).get("read") == 180.0

    # 3. Apify sends best-effort POST /v2/actor-runs/{run_id}/abort when still RUNNING after 3 wait windows (180s).
    monkeypatch.setenv("APIFY_API_TOKEN", "apify-secret-xyz")
    apify_calls: list[httpx.Request] = []

    def apify_still_running_handler(request: httpx.Request) -> httpx.Response:
        apify_calls.append(request)
        if request.method == "POST" and "/acts/" in str(request.url):
            actor_body = json.loads(request.content.decode("utf-8"))
            assert actor_body["htmlTransformer"] == "none"
            assert actor_body["removeElementsCssSelector"] == ""
            assert actor_body["saveHtml"] is True
            assert actor_body["saveMarkdown"] is False
            return httpx.Response(
                status_code=201,
                json={"data": {"id": "run_zombie_1", "status": "RUNNING", "usageTotalUsd": 0.002}},
            )
        if request.method == "GET" and "/v2/actor-runs/run_zombie_1" in str(request.url):
            return httpx.Response(
                status_code=200,
                json={"data": {"id": "run_zombie_1", "status": "RUNNING", "usageTotalUsd": 0.0075}},
            )
        if request.method == "POST" and str(request.url).endswith("/v2/actor-runs/run_zombie_1/abort"):
            return httpx.Response(status_code=200, json={"data": {"status": "ABORTING"}})
        raise AssertionError(f"Unexpected request: {request.method} {request.url}")

    async def _run_apify_zombie() -> object:
        async with httpx.AsyncClient(
            transport=httpx.MockTransport(apify_still_running_handler)
        ) as client:
            return await ApifyAdapter().fetch(client, t3_entry)

    zombie_res = asyncio.run(_run_apify_zombie())
    assert len(apify_calls) == 4
    abort_req = apify_calls[3]
    assert abort_req.method == "POST"
    assert str(abort_req.url) == "https://api.apify.com/v2/actor-runs/run_zombie_1/abort"
    assert abort_req.headers.get("Authorization") == "Bearer apify-secret-xyz"
    assert abort_req.extensions.get("timeout", {}).get("read") == 10.0
    assert zombie_res.http_status is None
    assert zombie_res.error == "apify_run_status:RUNNING"
    assert zombie_res.direct_cost_usd == pytest.approx(0.0075)

    # 4. Non-200 error snippet redaction, HTML stripping, single-line & 140-char cap.
    monkeypatch.setenv("ZENROWS_API_KEY", "zr-top-secret-key")

    def zr_400_handler(request: httpx.Request) -> httpx.Response:
        noisy_body = (
            '{"code":"RESP001","detail":"Domain blocked for key zr-top-secret-key\\n'
            + ("x" * 200)
            + '"}'
        )
        return httpx.Response(status_code=400, text=noisy_body)

    async def _run_zr_400() -> object:
        async with httpx.AsyncClient(transport=httpx.MockTransport(zr_400_handler)) as client:
            return await ZenRowsAdapter().fetch(client, t3_entry)

    zr_err_res = asyncio.run(_run_zr_400())
    assert zr_err_res.http_status == 400
    assert zr_err_res.error is not None
    assert zr_err_res.error.startswith("zenrows_http_400: ")
    assert "zr-top-secret-key" not in zr_err_res.error
    assert "[REDACTED]" in zr_err_res.error
    assert "\n" not in zr_err_res.error
    snippet_part = zr_err_res.error.split("zenrows_http_400: ", 1)[1]
    assert len(snippet_part) <= 140

    html_err = format_http_error(
        "zyte_http_502",
        "<!DOCTYPE html><html><head><title>502 Bad Gateway</title></head><body><h1>Bad Gateway</h1></body></html>",
        ("secret",),
    )
    assert html_err == "zyte_http_502: 502 Bad Gateway Bad Gateway"
    assert "<html" not in html_err


def test_local_connect_error_retry_and_no_retry_on_timeout_or_http_error(
    monkeypatch,
) -> None:
    import asyncio

    import httpx

    from harness.adapters import base as base_mod
    from harness.adapters.scrapedo import ScrapeDoAdapter

    monkeypatch.setattr(base_mod, "CONNECT_RETRY_DELAYS", (0.0, 0.0))
    monkeypatch.setenv("SCRAPEDO_API_KEY", "sd-retry-secret")

    t1_entry = {
        "id": "t1_retry_mock",
        "url": "https://example.org/static",
        "tier": "tier_1_static",
        "robots_checked_date": "2026-12-26",
        "expected_markers": ["ok"],
        "min_word_count": 1,
    }

    # 1. Transient ConnectError (2 failures -> succeeds on 3rd attempt).
    transient_attempts = 0

    def transient_handler(request: httpx.Request) -> httpx.Response:
        nonlocal transient_attempts
        transient_attempts += 1
        if transient_attempts <= 2:
            raise httpx.ConnectError("[Errno 11001] getaddrinfo failed", request=request)
        return httpx.Response(
            status_code=200,
            headers={"Scrape.do-Request-Cost": "1"},
            text="<html><body>ok</body></html>",
        )

    # 2. Persistent ConnectError stops after 3 attempts (1 initial + 2 retries) and redacts secret.
    persistent_attempts = 0

    def persistent_handler(request: httpx.Request) -> httpx.Response:
        nonlocal persistent_attempts
        persistent_attempts += 1
        raise httpx.ConnectError(
            "DNS failure for https://api.scrape.do/?token=sd-retry-secret",
            request=request,
        )

    # 3. ReadTimeout is never retried (strictly 1 attempt).
    timeout_attempts = 0

    def timeout_handler(request: httpx.Request) -> httpx.Response:
        nonlocal timeout_attempts
        timeout_attempts += 1
        raise httpx.ReadTimeout("timed out", request=request)

    # 4. Upstream HTTP 500 is never retried (strictly 1 attempt).
    http500_attempts = 0

    def http500_handler(request: httpx.Request) -> httpx.Response:
        nonlocal http500_attempts
        http500_attempts += 1
        return httpx.Response(status_code=500, text="upstream error")

    async def _run_all() -> tuple:
        adapter = ScrapeDoAdapter()
        async with httpx.AsyncClient(transport=httpx.MockTransport(transient_handler)) as c1:
            r_transient = await adapter.fetch(c1, t1_entry)
        async with httpx.AsyncClient(transport=httpx.MockTransport(persistent_handler)) as c2:
            r_persistent = await adapter.fetch(c2, t1_entry)
        async with httpx.AsyncClient(transport=httpx.MockTransport(timeout_handler)) as c3:
            r_timeout = await adapter.fetch(c3, t1_entry)
        async with httpx.AsyncClient(transport=httpx.MockTransport(http500_handler)) as c4:
            r_500 = await adapter.fetch(c4, t1_entry)
        return r_transient, r_persistent, r_timeout, r_500

    r_transient, r_persistent, r_timeout, r_500 = asyncio.run(_run_all())

    assert transient_attempts == 3
    assert r_transient.http_status == 200
    assert r_transient.error is None
    assert r_transient.reported_credits == 1.0

    assert persistent_attempts == 3
    assert r_persistent.http_status is None
    assert r_persistent.error is not None
    assert r_persistent.error.startswith("connect_error:")
    assert "sd-retry-secret" not in r_persistent.error
    assert "[REDACTED]" in r_persistent.error

    assert timeout_attempts == 1
    assert r_timeout.http_status is None
    assert r_timeout.error == "timeout:ReadTimeout"

    assert http500_attempts == 1
    assert r_500.http_status == 500
    assert r_500.error == "scrapedo_http_500: upstream error"


def test_evaluate_response_with_trace_emits_full_decision_trace() -> None:
    filler = " ".join(f"item{i}" for i in range(30))
    html = (
        "<html><head><title>Async Reference</title>"
        "<script>const hidden = 'Event Loop';</script></head>"
        f"<body><h1>Asynchronous I/O</h1><p>{filler}</p></body></html>"
    )
    traced = evaluate_response_with_trace(
        body=html,
        http_status=200,
        url_entry=SAMPLE_URL_ENTRY,
    )
    compact = evaluate_response(
        body=html,
        http_status=200,
        url_entry=SAMPLE_URL_ENTRY,
    )

    assert set(compact.keys()) == {
        "status",
        "clean",
        "block_reason",
        "word_count",
        "matched_markers",
        "content_bytes",
    }
    assert traced["status"] == "clean"
    assert traced["clean"] is True
    trace = traced["trace"]
    assert trace["min_word_count"] == 20
    assert trace["title"] == "Async Reference"
    assert "just a moment..." in trace["block_signatures_tested"]["tier1_text"]
    assert "px-captcha" in trace["block_signatures_tested"]["tier1_dom"]
    assert "hcaptcha" in trace["block_signatures_tested"]["tier2_embeddable"]
    assert trace["checks"] == {
        "no_error": True,
        "http_200": True,
        "no_tier1_block": True,
        "no_tier2_block": True,
        "meets_min_word_count": True,
        "has_expected_marker": True,
    }

    markers_by_name = {m["marker"]: m for m in trace["marker_results"]}
    assert markers_by_name["Asynchronous I/O"]["matched"] is True
    assert markers_by_name["Asynchronous I/O"]["in_visible_text"] is True
    assert isinstance(markers_by_name["Asynchronous I/O"]["visible_byte_offset"], int)
    # <script>-only markers must NOT count as matched, while raw offset is preserved in trace.
    assert markers_by_name["Event Loop"]["matched"] is False
    assert markers_by_name["Event Loop"]["in_visible_text"] is False
    assert markers_by_name["Event Loop"]["in_raw_body"] is True
    assert isinstance(markers_by_name["Event Loop"]["raw_byte_offset"], int)


def test_html_and_markdown_same_verdict_on_equivalent_prose() -> None:
    filler = " ".join(f"token{i}" for i in range(25))
    html = (
        "<html><head><title>Async Guide</title></head><body>"
        f"<h1>Asynchronous I/O</h1><p>The Event Loop schedules coroutines cleanly. {filler}</p>"
        "</body></html>"
    )
    markdown = (
        "# Asynchronous I/O\n\n"
        f"The Event Loop schedules coroutines cleanly. {filler}\n"
    )
    res_html = evaluate_response(body=html, http_status=200, url_entry=SAMPLE_URL_ENTRY)
    res_md = evaluate_response(body=markdown, http_status=200, url_entry=SAMPLE_URL_ENTRY)

    assert res_html["status"] == res_md["status"] == "clean"
    assert res_html["clean"] is res_md["clean"] is True
    assert res_html["matched_markers"] == res_md["matched_markers"]


def test_html_vs_markdown_parity_across_lists_titles_and_autolinks() -> None:
    # 1. Bullet lists must yield identical word_count and verdict.
    list_entry = {
        **SAMPLE_URL_ENTRY,
        "expected_markers": ["Asynchronous I/O"],
        "min_word_count": 15,
    }
    html_list = (
        "<html><body><h1>Asynchronous I/O</h1><ul>"
        "<li>one two</li><li>three four</li><li>five six</li>"
        "<li>seven eight</li><li>nine ten</li></ul></body></html>"
    )
    md_list = (
        "# Asynchronous I/O\n\n"
        "- one two\n- three four\n- five six\n- seven eight\n- nine ten\n"
    )
    res_html = evaluate_response(body=html_list, http_status=200, url_entry=list_entry)
    res_md = evaluate_response(body=md_list, http_status=200, url_entry=list_entry)
    assert res_html["word_count"] == res_md["word_count"] == 12
    assert res_html["status"] == res_md["status"] == "soft_block"
    assert res_html["block_reason"] == res_md["block_reason"] == "low_word_count"

    # 2. Tier-2 Access Denied heading/title must trigger identically in HTML and Markdown.
    long_filler = " ".join(f"w{i}" for i in range(300))
    title_entry = {
        **SAMPLE_URL_ENTRY,
        "expected_markers": ["Asynchronous I/O"],
        "min_word_count": 200,
    }
    html_denied = (
        f"<html><head><title>Access Denied</title></head>"
        f"<body><p>Asynchronous I/O {long_filler}</p></body></html>"
    )
    md_denied = f"# Access Denied\n\nAsynchronous I/O {long_filler}\n"
    ev_html_denied = evaluate_response(html_denied, 200, title_entry)
    ev_md_denied = evaluate_response(md_denied, 200, title_entry)
    assert ev_html_denied["status"] == ev_md_denied["status"] == "soft_block"
    assert ev_html_denied["block_reason"] == ev_md_denied["block_reason"] == "block_signature:access denied"

    # 3. Markdown autolinks <https://...> remain visible for marker matching.
    autolink_entry = {
        **SAMPLE_URL_ENTRY,
        "expected_markers": ["https://example.org/docs"],
        "min_word_count": 5,
    }
    md_auto = "Visit <https://example.org/docs> for complete API reference documentation."
    ev_auto = evaluate_response(md_auto, 200, autolink_entry)
    assert ev_auto["status"] == "clean"
    assert ev_auto["matched_markers"] == ["https://example.org/docs"]


def test_dormant_style_px_captcha_is_not_soft_block_but_active_dom_div_is() -> None:
    filler = " ".join(f"product{i}" for i in range(60))
    dormant_style_html = (
        "<html><head><title>Catalog</title>"
        "<style>#px-captcha-modal { background-color: white !important; }</style>"
        "<script>window.__px = 'px-captcha';</script></head>"
        f"<body><h1>Asynchronous   I/O</h1><p>Event\nLoop {filler}</p></body></html>"
    )
    res_clean = evaluate_response(dormant_style_html, 200, SAMPLE_URL_ENTRY)
    assert res_clean["status"] == "clean"
    assert res_clean["clean"] is True
    assert res_clean["matched_markers"] == ["Asynchronous I/O", "Event Loop"]

    active_wall_html = (
        "<html><head><title>Verify</title></head>"
        f'<body><div id="px-captcha"></div><p>Asynchronous I/O {filler}</p></body></html>'
    )
    res_blocked = evaluate_response(active_wall_html, 200, SAMPLE_URL_ENTRY)
    assert res_blocked["status"] == "soft_block"
    assert res_blocked["block_reason"] == "block_signature:px-captcha"
