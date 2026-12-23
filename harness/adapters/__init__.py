"""Registry of all 6 benchmarked scraping API adapters."""

from __future__ import annotations

from harness.adapters.apify import ApifyAdapter
from harness.adapters.base import AdapterResult, BaseAdapter
from harness.adapters.brightdata import BrightDataAdapter
from harness.adapters.firecrawl import FirecrawlAdapter
from harness.adapters.oxylabs import OxylabsAdapter
from harness.adapters.scrapingbee import ScrapingBeeAdapter
from harness.adapters.zyte import ZyteAdapter

ADAPTER_REGISTRY: dict[str, BaseAdapter] = {
    "firecrawl": FirecrawlAdapter(),
    "brightdata": BrightDataAdapter(),
    "zyte": ZyteAdapter(),
    "apify": ApifyAdapter(),
    "scrapingbee": ScrapingBeeAdapter(),
    "oxylabs": OxylabsAdapter(),
}

__all__ = [
    "ADAPTER_REGISTRY",
    "AdapterResult",
    "ApifyAdapter",
    "BaseAdapter",
    "BrightDataAdapter",
    "FirecrawlAdapter",
    "OxylabsAdapter",
    "ScrapingBeeAdapter",
    "ZyteAdapter",
]
