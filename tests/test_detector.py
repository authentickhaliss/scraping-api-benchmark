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
