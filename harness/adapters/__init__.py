"""Registry of all 6 benchmarked scraping API adapters."""

from __future__ import annotations

from harness.adapters.apify import ApifyAdapter
from harness.adapters.base import AdapterResult, BaseAdapter
from harness.adapters.firecrawl import FirecrawlAdapter
from harness.adapters.scraperapi import ScraperAPIAdapter
from harness.adapters.scrapingbee import ScrapingBeeAdapter
from harness.adapters.zenrows import ZenRowsAdapter
from harness.adapters.zyte import ZyteAdapter

ADAPTER_REGISTRY: dict[str, BaseAdapter] = {
    "firecrawl": FirecrawlAdapter(),
    "scraperapi": ScraperAPIAdapter(),
    "zyte": ZyteAdapter(),
    "apify": ApifyAdapter(),
    "scrapingbee": ScrapingBeeAdapter(),
    "zenrows": ZenRowsAdapter(),
}

__all__ = [
    "ADAPTER_REGISTRY",
    "AdapterResult",
    "ApifyAdapter",
    "BaseAdapter",
    "FirecrawlAdapter",
    "ScraperAPIAdapter",
    "ScrapingBeeAdapter",
    "ZenRowsAdapter",
    "ZyteAdapter",
]
