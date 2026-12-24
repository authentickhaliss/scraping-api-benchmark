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
