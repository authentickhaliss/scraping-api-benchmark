"""Offline unit tests for harness.detector."""

from __future__ import annotations

from harness.detector import evaluate_response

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
    assert captured_requests[0][1]["formats"] == ["html", "markdown"]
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


def test_scrapingbee_bearer_header_and_zenrows_timeout(monkeypatch) -> None:
    import asyncio
    import json
    from pathlib import Path

    import httpx

    from harness.adapters.scrapingbee import ScrapingBeeAdapter
    from harness.adapters.zenrows import ZENROWS_TIMEOUT_SECONDS, ZenRowsAdapter

    monkeypatch.setenv("SCRAPINGBEE_API_KEY", "spb-test-secret")
    monkeypatch.setenv("ZENROWS_API_KEY", "zr-test-secret")

    spb_requests: list[httpx.Request] = []
    zr_requests: list[httpx.Request] = []

    def spb_handler(request: httpx.Request) -> httpx.Response:
        spb_requests.append(request)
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
        async with httpx.AsyncClient(transport=httpx.MockTransport(spb_handler)) as spb_client:
            await ScrapingBeeAdapter().fetch(spb_client, tier3_entry)
        async with httpx.AsyncClient(transport=httpx.MockTransport(zr_handler)) as zr_client:
            await ZenRowsAdapter().fetch(zr_client, tier3_entry)

    asyncio.run(_run())

    assert len(spb_requests) == 1
    req = spb_requests[0]
    assert str(req.url).startswith("https://app.scrapingbee.com/api/v1")
    assert req.headers.get("Authorization") == "Bearer spb-test-secret"
    assert "api_key" not in req.url.params
    assert req.url.params.get("render_js") == "true"
    assert req.url.params.get("premium_proxy") == "true"

    assert ZENROWS_TIMEOUT_SECONDS == 180.0
    assert len(zr_requests) == 1
    timeout_ext = zr_requests[0].extensions.get("timeout", {})
    assert timeout_ext.get("read") == 180.0

    pricing_path = Path(__file__).resolve().parents[1] / "harness" / "pricing_rules.json"
    pricing_rules = json.loads(pricing_path.read_text(encoding="utf-8"))
    assert pricing_rules["last_updated_utc"] == "2026-12-24T00:00:00Z"
    assert len(pricing_rules["providers"]) == 6
    assert all(
        cfg["verified_by_human"] is True
        for cfg in pricing_rules["providers"].values()
    )


def test_reported_credits_headers_and_scraperapi_tier4_params(monkeypatch) -> None:
    import asyncio
    import json
    from pathlib import Path

    import httpx
    import pytest

    from harness.adapters.base import parse_credit_header
    from harness.adapters.scraperapi import SCRAPERAPI_TIMEOUT_SECONDS, ScraperAPIAdapter
    from harness.adapters.scrapingbee import ScrapingBeeAdapter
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
    monkeypatch.setenv("SCRAPINGBEE_API_KEY", "spb-test-secret")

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

    def spb_handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(
            status_code=200,
            headers={"Spb-cost": "75"},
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
        async with httpx.AsyncClient(transport=httpx.MockTransport(spb_handler)) as c3:
            spb_res = await ScrapingBeeAdapter().fetch(c3, tier4_entry)
        return sa_res, zr_res, spb_res

    sa_res, zr_res, spb_res = asyncio.run(_run())

    assert len(sa_requests) == 1
    sa_req = sa_requests[0]
    assert sa_req.url.params.get("render") == "true"
    assert sa_req.url.params.get("premium") == "true"
    assert "ultra_premium" not in sa_req.url.params
    assert sa_req.extensions.get("timeout", {}).get("read") == SCRAPERAPI_TIMEOUT_SECONDS
    assert sa_res.mode_used == "premium_proxy_with_js"
    assert sa_res.reported_credits == pytest.approx(25.0)
    assert zr_res.reported_credits == pytest.approx(25.0)
    assert spb_res.reported_credits == pytest.approx(75.0)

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


def test_scrapingbee_3xx_redirect_zyte_150s_timeout_apify_abort_and_error_snippets(
    monkeypatch,
) -> None:
    import asyncio
    import json
    from pathlib import Path

    import httpx
    import pytest

    from harness.adapters.apify import APIFY_ABORT_TIMEOUT_SECONDS, ApifyAdapter
    from harness.adapters.base import format_http_error
    from harness.adapters.scrapingbee import SCRAPINGBEE_TIMEOUT_SECONDS, ScrapingBeeAdapter
    from harness.adapters.zenrows import ZenRowsAdapter
    from harness.adapters.zyte import ZYTE_TIMEOUT_SECONDS, ZyteAdapter
    from harness.pricing import calculate_attempt_cost

    assert SCRAPINGBEE_TIMEOUT_SECONDS == 150.0
    assert ZYTE_TIMEOUT_SECONDS == 150.0
    assert APIFY_ABORT_TIMEOUT_SECONDS == 10.0

    pricing_path = Path(__file__).resolve().parents[1] / "harness" / "pricing_rules.json"
    pricing_rules = json.loads(pricing_path.read_text(encoding="utf-8"))

    # 1. ScrapingBee 301 initial hop + outer 200 stays 200 (clean & billed), while 404 stays 404.
    monkeypatch.setenv("SCRAPINGBEE_API_KEY", "spb-secret-xyz")
    spb_calls: list[httpx.Request] = []
    spb_headers_queue = [
        {"Spb-initial-status-code": "301", "Spb-cost": "25"},
        {"Spb-initial-status-code": "404", "Spb-cost": "25"},
    ]

    def spb_redirect_handler(request: httpx.Request) -> httpx.Response:
        idx = len(spb_calls)
        spb_calls.append(request)
        filler = " ".join(f"gpu{i}" for i in range(40))
        return httpx.Response(
            status_code=200,
            headers=spb_headers_queue[idx],
            text=f"<html><body><h1>Graphics Cards</h1><p>$499 {filler}</p></body></html>",
        )

    t3_entry = {
        "id": "t3_redirect_mock",
        "url": "https://example.org/gpus",
        "tier": "tier_3_ecommerce",
        "robots_checked_date": "2026-12-24",
        "expected_markers": ["Graphics Cards", "$"],
        "min_word_count": 20,
    }

    async def _run_spb() -> tuple:
        async with httpx.AsyncClient(
            transport=httpx.MockTransport(spb_redirect_handler)
        ) as client:
            adapter = ScrapingBeeAdapter()
            r_301 = await adapter.fetch(client, t3_entry)
            r_404 = await adapter.fetch(client, t3_entry)
            return r_301, r_404

    res_301, res_404 = asyncio.run(_run_spb())
    assert spb_calls[0].extensions.get("timeout", {}).get("read") == 150.0
    assert res_301.http_status == 200
    assert res_301.reported_credits == pytest.approx(25.0)
    ev_301 = evaluate_response(res_301.raw_body, res_301.http_status, t3_entry)
    assert ev_301["clean"] is True
    cost_301 = calculate_attempt_cost(
        provider="scrapingbee",
        mode=res_301.mode_used,
        http_status=res_301.http_status,
        clean=ev_301["clean"],
        pricing_rules=pricing_rules,
    )
    assert cost_301["billed"] is True
    assert cost_301["credits_charged"] == pytest.approx(25.0)
    assert res_404.http_status == 404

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
    assert zyte_calls[0].extensions.get("timeout", {}).get("read") == 150.0

    # 3. Apify sends best-effort POST /v2/actor-runs/{run_id}/abort when still RUNNING after poll.
    monkeypatch.setenv("APIFY_API_TOKEN", "apify-secret-xyz")
    apify_calls: list[httpx.Request] = []

    def apify_still_running_handler(request: httpx.Request) -> httpx.Response:
        apify_calls.append(request)
        if request.method == "POST" and "/acts/" in str(request.url):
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
    assert len(apify_calls) == 3
    abort_req = apify_calls[2]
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
