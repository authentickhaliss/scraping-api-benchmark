# Web Scraping & AI Data API Benchmark

An open-source, reproducible Python benchmark measuring the real-world reliability of 6 web scraping APIs (ScraperAPI, Zyte, Firecrawl, Apify, Scrape.do, and ZenRows) across 25 public URLs spanning static pages, JS-heavy SPAs, e-commerce listings, and anti-bot protected targets. Instead of relying on advertised base-credit pricing, it measures true cost per 1,000 **clean** pages alongside HTTP-200 soft-block rates, p50/p95 latency, and failed-request billing rules.

## Editorial Independence

No provider has paid for inclusion, placement, or ranking. Any affiliate links on the companion website are disclosed on every page and never affect methodology, scoring, or scoreboard order.

## How to Reproduce

1. **Clone the repository and create a virtual environment (Python 3.11+):**
   ```bash
   git clone https://github.com/authentickhaliss/scraping-api-benchmark.git
   cd scraping-api-benchmark
   python -m venv .venv
   # Linux / macOS:
   source .venv/bin/activate
   # Windows (PowerShell):
   .venv\Scripts\Activate.ps1
   ```

2. **Install dependencies:**
   ```bash
   pip install -r requirements.txt
   ```

3. **Configure API credentials locally:**
   ```bash
   cp .env.example .env
   ```
   Populate `.env` with your own provider API keys. `.env` is git-ignored and never logged or exported into benchmark artifacts.

4. **Run the dry-run validation check (zero network calls, zero credits spent):**
   ```bash
   python -m harness.run --limit 1 --dry-run
   ```

5. **Execute the full benchmark suite:**
   ```bash
   python -m harness.run --output results/results.json
   ```
   Optional flags: `--provider`/`--providers firecrawl,scraperapi,...`, `--tier t1|t2|t3|t4`, `--url <url_id>`, `--only-failed [results/results.json]`, `--limit N`, `--concurrency N` (default `3`), `--per-provider-concurrency N` (default `2`), `--save-raw debug/`. Filtered diagnostic runs default to `results/diagnostic_<timestamp>.json` and never overwrite `results/results.json` unless `--write-results` and explicit `--output` are passed.

## Methodology & Schema

See [`SPEC.md`](./SPEC.md) for the full technical specification, including:
- The 4-tier URL test suite structure and `robots.txt` eligibility criteria
- Deterministic soft-block vs. clean-page classification rules
- Effective cost per 1,000 clean pages calculation
- Canonical `results/results.json` output schema

## Disclaimer

This benchmark evaluates automated API performance solely against public, unauthenticated URLs whose `robots.txt` does not disallow all user agents. The repository publishes request performance metadata only (`results/results.json`) and never stores or republishes scraped HTML or third-party page content.

## License

Released under the [MIT License](./LICENSE).
