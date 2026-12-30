# Technical Specification (`scraping-api-benchmark`)

## Neutrality & Editorial Independence

*No provider has paid for inclusion, placement, or ranking. Any affiliate links on the companion website are disclosed on every page and never affect methodology, scoring, or scoreboard order.*

---

## Providers Tested (6)

1. **ScraperAPI** — Standard API (`api.scraperapi.com`)
2. **Zyte** — Zyte API
3. **Firecrawl** — `/v2/scrape` API
4. **Apify** — Web Scraper / Actor API
5. **Scrape.do** — Web Scraping API (`api.scrape.do`)
6. **ZenRows** — Fetch API (`/v1/`)

---

## URL Test Suite (25 Public URLs Across 4 Tiers)

The canonical target list lives in `harness/urls.json` (created during Phase 1). Only public, unauthenticated pages whose `robots.txt` does not disallow all crawlers (`Disallow: /` under `User-agent: *`) are eligible.

| Tier | Category | Count | Description |
| :--- | :--- | :---: | :--- |
| **Tier 1** | Static / Baseline | 5 | Server-rendered public documentation and reference pages. |
| **Tier 2** | Heavy JS / SPAs | 6 | Client-rendered applications requiring headless browser execution. |
| **Tier 3** | E-Commerce & Listings | 7 | Public product and catalog pages with dynamic price/stock elements. |
| **Tier 4** | Strict Anti-Bot | 7 | Public sites protected by Cloudflare, Akamai, or DataDome challenges. |

### Required Fields per URL Entry (`harness/urls.json`)

Every entry in `harness/urls.json` MUST define:
- `id` (`string`): Stable slug identifier (e.g., `"t1-python-docs"`).
- `url` (`string`): Full `https://` target URL.
- `tier` (`integer`): `1`, `2`, `3`, or `4`.
- `robots_checked_date` (`string`): ISO-8601 date (`YYYY-MM-DD`) when `robots.txt` eligibility was last verified.
- `expected_markers` (`string[]`): Non-empty list of ground-truth substrings or structural markers expected on a genuinely rendered target page.
- `min_word_count` (`integer`): Minimum visible word count threshold to reject empty SPA shells or stub responses.

---

## Dry-Run Behavior (`--dry-run`)

Running the harness with `--dry-run`:
1. Performs **zero** network or provider API calls and consumes zero API credits.
2. Validates that `harness/urls.json` and `harness/pricing_rules.json` parse as valid JSON.
3. Asserts that every URL entry contains all required fields (`id`, `url`, `tier`, `robots_checked_date`, `expected_markers`, `min_word_count`) with valid types and non-empty markers.
4. Asserts that every configured provider adapter has a matching pricing definition in `harness/pricing_rules.json`.
5. Prints per-provider and per-attempt modeled credits & USD, adapter timeout & retry policy, redacted request specs, and resolved output path.

---

## Harness v0.2.0 Parity & Execution Policy

- **Raw-DOM HTML parity:** All 6 adapters return untransformed post-render DOM HTML (`Firecrawl` requests `formats: ["rawHtml"]`; `Apify` sets `htmlTransformer: "none"`, `removeElementsCssSelector: ""`, `saveHtml: true`, `saveMarkdown: false`, and uses `playwright:firefox` on Tiers 2–4).
- **Uniform timeout:** All 6 adapters enforce a uniform `180s` client timeout (Apify allows up to `3 × 60s` `waitForFinish` windows before `/abort`).
- **Concurrency:** Global `asyncio.Semaphore(3)` paired with a per-provider `asyncio.Semaphore(2)` (`--per-provider-concurrency`, default `2`) to respect provider free-tier concurrency ceilings.
- **Header-first credit billing:** `pricing.py` prefers live per-request `reported_credits` headers (`sa-credit-cost`, `Scrape.do-Request-Cost`, `X-Request-Credits`) when present and falls back to documented `credit_multipliers` only when absent.
- **Diagnostic mode & clobber guard:** Filtered runs (`--provider`, `--tier`, `--url`, `--only-failed`, `--limit`) default to `results/diagnostic_<timestamp>.json` and refuse to overwrite `results/results.json` unless both `--write-results` and explicit `--output` are passed. Optional `--save-raw debug/` writes git-ignored raw payloads, response headers, and full validator decision traces.

---

## Soft-Block Detection Rules

Many targets return HTTP `200 OK` while serving a bot challenge, CAPTCHA interstitial, or unhydrated JavaScript shell. Every response is classified deterministically into one of three outcomes:

### 1. `clean` (`clean: true`)
A response is marked `clean: true` **ONLY IF ALL** of the following hold:
- `http_status == 200`
- `word_count >= min_word_count` (computed on visible text after stripping `<script>`, `<style>`, `<noscript>`, with Markdown syntax normalization if non-HTML text is supplied)
- At least one string in `expected_markers` matches **visible text** (case-insensitive, whitespace-normalized; never unexecuted `<script>` or `<head>` markup)
- **Zero** known block signatures match (active non-ignored DOM tags/attributes and visible text; dormant `<style>`/`<script>` strings are excluded from DOM signature checks), including:
  - Cloudflare challenge markers (`"Just a moment..."`, `cf-browser-verification`, `/cdn-cgi/challenge-platform/`)
  - CAPTCHA interstitials (reCAPTCHA, hCaptcha, Turnstile, DataDome, PerimeterX challenge frames)
  - Generic WAF denial text (`"Access Denied"`, `"Request blocked"`, `"Pardon Our Interruption"`, `"Verify you are human"`)
  - Empty SPA shells (boilerplate root `<div id="app"></div>` / `<div id="__next"></div>` failing `min_word_count`)

### 2. `soft_block` (`clean: false`)
- `http_status == 200`, **AND** one or more `clean` checks failed (block signature detected, missing `expected_markers`, or `word_count < min_word_count`).

### 3. `hard_error` (`clean: false`)
- Non-200 HTTP status (`401`, `403`, `404`, `429`, `5xx`, provider error status) or request timeout / connection failure.

---

## Core Metrics

Metrics are aggregated per provider across all attempted URLs (and broken down by tier):

- `success_rate_pct`: `(clean_count / total_attempts) * 100`
- `soft_block_rate_pct`: `(soft_block_count / total_attempts) * 100`
- `p50_latency_ms`: Median end-to-end wall-clock request latency in milliseconds.
- `p95_latency_ms`: 95th-percentile end-to-end wall-clock request latency in milliseconds.
- `effective_cost_per_1k_clean_usd`: Realized USD cost per 1,000 **clean** pages, calculated using `harness/pricing_rules.json` (created in Phase 1). Accounts for:
  - Tier-appropriate feature multipliers (e.g., headless JS rendering, residential/stealth proxy tiers).
  - Provider billing rules on unsuccessful outcomes (whether credits are charged on HTTP `403`/`404`/`429` or HTTP `200` `soft_block` responses).
  - Formula: `(total_billed_cost_usd / clean_count) * 1000` (`null` if `clean_count == 0`).

---

## Canonical `results/results.json` Schema

Raw HTML or scraped text is **never** written to `results/results.json`. Only per-request metadata and provider summaries are stored:

```json
{
  "run_id": "20261230T010000Z",
  "timestamp_utc": "2026-12-30T01:00:00Z",
  "harness_version": "0.2.0",
  "git_sha": "0000000000000000000000000000000000000000",
  "pricing_basis": "entry_paid_plan_with_reported_credits",
  "url_count": 25,
  "providers": [
    {
      "provider_id": "firecrawl",
      "provider_name": "Firecrawl",
      "product_tested": "Scrape API (/v2/scrape)",
      "provider": "firecrawl",
      "total_attempts": 25,
      "clean_count": 22,
      "soft_block_count": 2,
      "hard_error_count": 1,
      "success_rate_pct": 88.0,
      "soft_block_rate_pct": 8.0,
      "p50_latency_ms": 2140.0,
      "p95_latency_ms": 6420.0,
      "total_cost_usd": 0.048,
      "effective_cost_per_1k_clean_usd": 2.1818
    }
  ],
  "runs": [
    {
      "provider": "firecrawl",
      "url_id": "t4_01_scrapingcourse_cf",
      "tier": "tier_4_antibot",
      "mode_used": "stealth_proxy_with_js",
      "http_status": 200,
      "status": "clean",
      "clean": true,
      "block_reason": null,
      "latency_ms": 3480.0,
      "content_bytes": 148320,
      "word_count": 1245,
      "matched_markers": [
        "You bypassed the Cloudflare challenge"
      ],
      "billed": true,
      "credits_charged": 1.0,
      "reported_credits": null,
      "cost_usd": 0.0012667,
      "error": null,
      "started_at_utc": "2026-12-30T01:00:00Z",
      "finished_at_utc": "2026-12-30T01:00:03Z"
    }
  ]
}
```
