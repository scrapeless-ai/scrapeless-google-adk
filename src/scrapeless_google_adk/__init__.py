"""Native Scrapeless tools for Google ADK."""

from .browser import browser_session
from .jobs import (
    ai_scraper_result,
    ai_scraper_start,
    crawl_cancel,
    crawl_result,
    crawl_start,
    scrape_result,
    scrape_start,
)
from .pages import (
    google_page,
    scrape_html,
    scrape_markdown,
    scrape_plaintext,
    scrape_screenshot,
)
from .platform import account_action
from .search import google_search, search_result, shopping_search, web_search
from .sources import (
    amazon_scrape,
    google_trends,
    google_vertical,
    source_result,
    tiktok_scrape,
)

__all__ = [
    "account_action",
    "ai_scraper_result",
    "ai_scraper_start",
    "amazon_scrape",
    "browser_session",
    "crawl_cancel",
    "crawl_result",
    "crawl_start",
    "google_page",
    "google_search",
    "google_trends",
    "google_vertical",
    "scrape_html",
    "scrape_markdown",
    "scrape_plaintext",
    "scrape_result",
    "scrape_screenshot",
    "scrape_start",
    "search_result",
    "shopping_search",
    "source_result",
    "tiktok_scrape",
    "web_search",
]

# One callable per tool. web_search remains a compatibility alias.
TOOL_NAMES = sorted(set(__all__) - {"web_search"})
