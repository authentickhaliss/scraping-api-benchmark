"""Zero-dependency robots.txt eligibility checker for harness/urls.json."""

from __future__ import annotations

import argparse
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timezone
import gzip
import json
from pathlib import Path
import socket
import urllib.error
import urllib.parse
import urllib.request
import urllib.robotparser

DEFAULT_URLS_PATH = Path(__file__).resolve().parent / "urls.json"
TIMEOUT_SECONDS = 10
USER_AGENT = (
    "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
    "AppleWebKit/537.36 (KHTML, like Gecko) "
    "Chrome/131.0.0.0 Safari/537.36"
)
WAF_CHALLENGE_MARKERS = (
    "just a moment...",
    "cf-browser-verification",
    "/cdn-cgi/challenge-platform/",
    "access denied",
    "pardon our interruption",
    "verify you are human",
)


def _looks_like_waf_html(body: str, content_type: str) -> bool:
    lower = body.lower()
    if "text/html" not in content_type.lower() and "<html" not in lower[:512]:
        return False
    has_robots_directive = any(
        token in lower for token in ("user-agent:", "disallow:", "allow:", "sitemap:")
    )
    if has_robots_directive:
        return False
    return any(marker in lower for marker in WAF_CHALLENGE_MARKERS)


def fetch_domain_robots(netloc: str) -> tuple[str, str | int, urllib.robotparser.RobotFileParser | None]:
    """Fetch https://<netloc>/robots.txt and return (domain_state, http_code, parser)."""
    robots_url = f"https://{netloc}/robots.txt"
    req = urllib.request.Request(
        robots_url,
        headers={
            "User-Agent": USER_AGENT,
            "Accept": "text/plain,*/*;q=0.8",
        },
    )
    try:
        with urllib.request.urlopen(req, timeout=TIMEOUT_SECONDS) as resp:
            code = resp.getcode() or 200
            raw = resp.read()
            if resp.headers.get("Content-Encoding", "").lower() == "gzip":
                raw = gzip.decompress(raw)
            content_type = resp.headers.get("Content-Type", "")
            text = raw.decode("utf-8", errors="replace")

            if code == 200:
                if _looks_like_waf_html(text, content_type):
                    return ("MANUAL_CHECK", code, None)
                parser = urllib.robotparser.RobotFileParser()
                parser.parse(text.splitlines())
                return ("OK", code, parser)
            if code == 404:
                return ("NOT_FOUND_ALLOW", code, None)
            return ("MANUAL_CHECK", code, None)
    except urllib.error.HTTPError as exc:
        if exc.code == 404:
            return ("NOT_FOUND_ALLOW", 404, None)
        return ("MANUAL_CHECK", exc.code, None)
    except (TimeoutError, socket.timeout):
        return ("MANUAL_CHECK", "TIMEOUT", None)
    except urllib.error.URLError as exc:
        if isinstance(exc.reason, (TimeoutError, socket.timeout)):
            return ("MANUAL_CHECK", "TIMEOUT", None)
        return ("MANUAL_CHECK", "ERR", None)
    except Exception:
        return ("MANUAL_CHECK", "ERR", None)


def evaluate_urls(entries: list[dict]) -> list[dict]:
    netlocs = sorted({urllib.parse.urlparse(item["url"]).netloc for item in entries})
    domain_cache: dict[str, tuple[str, str | int, urllib.robotparser.RobotFileParser | None]] = {}

    with ThreadPoolExecutor(max_workers=8) as pool:
        for netloc, result in zip(netlocs, pool.map(fetch_domain_robots, netlocs)):
            domain_cache[netloc] = result

    results: list[dict] = []
    for item in entries:
        url = item["url"]
        netloc = urllib.parse.urlparse(url).netloc
        domain_state, http_code, parser = domain_cache[netloc]

        if domain_state == "NOT_FOUND_ALLOW":
            status = "ALLOWED"
        elif domain_state == "OK" and parser is not None:
            status = "ALLOWED" if parser.can_fetch("*", url) else "DISALLOWED"
        else:
            status = "MANUAL_CHECK"

        results.append(
            {
                "id": item["id"],
                "tier": item["tier"],
                "url": url,
                "status": status,
                "http_code": http_code,
            }
        )
    return results


def print_summary_table(results: list[dict]) -> None:
    id_w = max(len("id"), *(len(str(r["id"])) for r in results))
    tier_w = max(len("tier"), *(len(str(r["tier"])) for r in results))
    status_w = max(len("status"), *(len(str(r["status"])) for r in results))
    code_w = max(len("http_code"), *(len(str(r["http_code"])) for r in results))

    header = f"{'id':<{id_w}}  {'tier':<{tier_w}}  {'status':<{status_w}}  {'http_code':<{code_w}}"
    sep = f"{'-' * id_w}  {'-' * tier_w}  {'-' * status_w}  {'-' * code_w}"
    print(header)
    print(sep)
    for r in results:
        print(
            f"{str(r['id']):<{id_w}}  "
            f"{str(r['tier']):<{tier_w}}  "
            f"{str(r['status']):<{status_w}}  "
            f"{str(r['http_code']):<{code_w}}"
        )

    counts = {"ALLOWED": 0, "DISALLOWED": 0, "MANUAL_CHECK": 0}
    for r in results:
        counts[r["status"]] = counts.get(r["status"], 0) + 1
    print(sep)
    print(
        f"Summary ({len(results)} URLs): "
        f"ALLOWED={counts['ALLOWED']}, "
        f"DISALLOWED={counts['DISALLOWED']}, "
        f"MANUAL_CHECK={counts['MANUAL_CHECK']}"
    )


def main() -> int:
    argp = argparse.ArgumentParser(description="Check robots.txt rules for harness/urls.json")
    argp.add_argument(
        "--stamp",
        action="store_true",
        help="Update robots_checked_date (UTC YYYY-MM-DD) in urls.json for ALLOWED entries only.",
    )
    argp.add_argument(
        "--urls-file",
        type=Path,
        default=DEFAULT_URLS_PATH,
        help="Path to urls.json (defaults to harness/urls.json).",
    )
    args = argp.parse_args()

    with args.urls_file.open("r", encoding="utf-8") as fh:
        payload = json.load(fh)

    entries = payload.get("urls", [])
    results = evaluate_urls(entries)
    print_summary_table(results)

    if args.stamp:
        today_utc = datetime.now(timezone.utc).strftime("%Y-%m-%d")
        status_by_id = {r["id"]: r["status"] for r in results}
        stamped_count = 0
        for entry in entries:
            if status_by_id.get(entry["id"]) == "ALLOWED":
                entry["robots_checked_date"] = today_utc
                stamped_count += 1
            else:
                entry["robots_checked_date"] = None

        with args.urls_file.open("w", encoding="utf-8", newline="\n") as fh:
            json.dump(payload, fh, indent=2)
            fh.write("\n")
        print(f"Stamped robots_checked_date={today_utc} on {stamped_count} ALLOWED entries.")

    return 0


if __name__ == "__main__":
    raise SystemExit(main())
