# AGENTS.md

## Project
Open-source monthly Python benchmark testing 6 web scraping APIs across 25 public URLs. Outputs `results/results.json` metadata only.

## Stack
- Python 3.11+
- Async HTTP (`httpx`), `python-dotenv`, `pytest`
- Local CLI execution only (no server, database, or dashboard in this repository)

## Hard Security & Legal Rules
1. **Zero Secret Leaks:** NEVER paste, print, log, or commit API keys or `.env` contents into chat, logs, JSON output, exception tracebacks, or commit messages.
2. **Ignore Verification:** Verify `.gitignore` includes `.env`, `.env.*` (with `!.env.example`), `*.key`, and `raw_html/` before every commit.
3. **Metadata-Only Output:** NEVER commit or persist scraped HTML, markdown, or page text. Output metadata only (HTTP status, latency, byte length, word count, marker match boolean, classification, and calculated request cost).
4. **Public & Allowed Targets Only:** Only include public, unauthenticated URLs whose `robots.txt` does not specify `Disallow: /` for all user agents (`User-agent: *`).

## Verification Commands
Update paths here if module locations change:
- **Lint / syntax check:** `python -m py_compile harness/*.py harness/adapters/*.py tests/*.py`
- **Unit tests:** `pytest -q`
- **Dry run (no network calls):** `python -m harness.run --limit 1 --dry-run`
- **Full benchmark run:** `python -m harness.run --output results/results.json`

## Definition of Done
- All verification commands pass cleanly.
- `git status` and `git diff` contain zero secrets, `.env` files, or raw HTML artifacts.
- `README.md` and `SPEC.md` are updated whenever CLI flags, adapter rules, or the `results/results.json` schema change.
