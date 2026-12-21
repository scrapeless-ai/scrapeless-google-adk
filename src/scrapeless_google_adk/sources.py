"""Structured data sources with bounded results and resumable requests."""

import asyncio
import json
import re
from typing import Literal
from urllib.parse import urlsplit

from google.adk.tools import FunctionTool
from scrapeless import ScrapelessError
from scrapeless.types import ScrapingTaskRequest

from ._common import client, error, query_task, request_error, valid_id, valid_url

MODES = {
    "images": "isch",
    "local": "lcl",
    "videos": "vid",
    "web": "web",
    "jobs": "jobs",
    "news": "nws",
    "short_videos": "svid",
}
TREND_TYPES = (
    "autocomplete",
    "interest_over_time",
    "compared_breakdown_by_region",
    "interest_by_subregion",
    "related_queries",
    "related_topics",
    "trending_now",
)


def _clean(value, limit, depth=0):
    if depth > 7:
        return None
    if isinstance(value, list):
        return [_clean(v, limit, depth + 1) for v in value[:limit]]
    if isinstance(value, dict):
        return {
            k: _clean(v, limit, depth + 1)
            for k, v in value.items()
            if k.lower()
            not in (
                "api_key",
                "token",
                "cookie",
                "headers",
                "raw_html",
                "html",
                "search_metadata",
                "search_parameters",
            )
        }
    return value[:1600] if isinstance(value, str) else value


def _response(response, limit, task_id=None):
    if not isinstance(response, dict):
        return error("Invalid source response.", task_id)
    body = response.get("data")
    if isinstance(body, dict):
        if (
            body.get("error")
            or body.get("status") in ("error", "failed")
            or body.get("success") is False
        ):
            return error("Source returned an error.", task_id)
        received = body.get("taskId") or body.get("task_id")
        if received and task_id and received != task_id:
            return error("Unexpected source task ID.", task_id)
        task_id = task_id or received
    if response.get("status") in (201, 202, 204) and valid_id(task_id):
        return {"status": "pending", "task_id": task_id, "limit": limit}
    if response.get("status") != 200 or not isinstance(body, (dict, list)):
        return error("Source request failed.", task_id)
    if isinstance(body, dict):
        if body.get("code") not in (None, 0, 200, "0", "200"):
            return error("Source returned a failure code.", task_id)
        body = {
            k: v
            for k, v in body.items()
            if k
            not in (
                "taskId",
                "task_id",
                "status",
                "message",
                "code",
                "success",
                "metadata",
                "parameters",
                "pagination",
                "search_information",
                "filters",
                "related_searches",
                "local_map",
                "people_also_search_for",
                "suggested_searches",
            )
        }
    if isinstance(body, dict):
        for key in ("result", "task_result", "data"):
            nested = body.get(key)
            if isinstance(nested, dict) and (
                nested.get("error")
                or nested.get("success") is False
                or nested.get("status") in ("error", "failed")
            ):
                return error("Source returned an error.", task_id)
    data = _clean(body, limit)
    if not data or (isinstance(data, dict) and not any(data.values())):
        return error("No usable source data returned.", task_id)
    truncated = data != body
    text = json.dumps(data, ensure_ascii=False, separators=(",", ":"))
    # Keep large nested payloads structured instead of cutting a JSON string in half.
    arrays = []

    def collect(value):
        if isinstance(value, list):
            if len(value) > 1:
                arrays.append(value)
            for item in value:
                collect(item)
        elif isinstance(value, dict):
            for item in value.values():
                collect(item)

    while len(text) > 24000:
        arrays.clear()
        collect(data)
        if not arrays:
            return error("Result exceeds the structured response budget.", task_id)
        largest = max(arrays, key=len)
        del largest[(len(largest) + 1) // 2 :]
        truncated = True
        text = json.dumps(data, ensure_ascii=False, separators=(",", ":"))
    return {
        "status": "success",
        "task_id": task_id,
        "data": data,
        "truncated": truncated,
    }


async def _start(service, actor, params, limit):
    if type(limit) is not int or not 1 <= limit <= 100:
        return error("Use a result limit from 1 to 100.")
    try:
        # The SDK forces async mode and adds unset fields. These routes also
        # support direct results and can fail during a forced async lookup.
        if params.get("tbm") == "web" or actor == "scraper.tiktok.shop.page":
            response = await asyncio.to_thread(
                service.request,
                "/api/v1/scraper/request",
                "POST",
                {"actor": actor, "input": params},
                additional_headers={"x-api-token": service.api_key},
                response_with_status=True,
            )
            return _response(response, limit)
        req = ScrapingTaskRequest(actor=actor, input=params)
        return _response(await asyncio.to_thread(service.create_task, req), limit)
    except ScrapelessError as exc:
        return request_error(exc)


def source_result(*, api_key=None):
    service = client(api_key).scraping

    async def source_result(task_id: str, limit: int = 10) -> dict:
        """Check the original vertical, Trends, Amazon or TikTok job. Reuse its limit."""
        if not valid_id(task_id) or type(limit) is not int or not 1 <= limit <= 100:
            return error("Invalid source task ID or limit.")
        try:
            return _response(
                await query_task(service.get_task_result, task_id), limit, task_id
            )
        except ScrapelessError as exc:
            return request_error(exc, task_id)

    return FunctionTool(source_result)


def google_vertical(*, api_key=None):
    service = client(api_key).scraping

    async def google_vertical(
        query: str,
        mode: str,
        gl: str = "",
        hl: str = "",
        location: str = "",
        google_domain: str = "",
        start: int = 0,
        limit: int = 10,
        uule: str = "",
        tbs: str = "",
    ) -> dict:
        """Search Google images, local, videos, web, jobs, news or short_videos. For pending call source_result."""
        if mode not in MODES or not query.strip() or not 0 <= start <= 1000:
            return error("Select a supported mode, query and nonnegative offset.")
        if location and uule:
            return error("Choose location or uule, not both.")
        if mode != "web":
            gl, hl = gl or "us", hl or "en"
        if (gl and not re.fullmatch("[a-zA-Z]{2}", gl)) or (
            hl and not re.fullmatch("[a-zA-Z-]{2,10}", hl)
        ):
            return error("Invalid country or language.")
        inputs = {"q": query, "tbm": MODES[mode]}
        for key, value in (
            ("gl", gl),
            ("hl", hl),
            ("start", start),
            ("location", location),
            ("uule", uule),
            ("tbs", tbs),
            ("google_domain", google_domain),
        ):
            if value:
                inputs[key] = value
        return await _start(service, "scraper.google.search", inputs, limit)

    return FunctionTool(google_vertical)


def google_trends(*, api_key=None):
    service = client(api_key).scraping

    async def google_trends(
        query: str = "",
        data_type: str = "interest_over_time",
        geo: str = "US",
        date_range: str = "today 12-m",
        hl: str = "en",
        category: str = "0",
        tz: str = "0",
        limit: int = 60,
        hours: int = 24,
    ) -> dict:
        """Google Trends: interest_over_time, compared_breakdown_by_region, interest_by_subregion, related_queries, related_topics, autocomplete or trending_now. Reuse source_result for pending jobs."""
        if data_type not in TREND_TYPES or (
            not query.strip() and data_type != "trending_now"
        ):
            return error("Invalid Trends query or data type.")
        if data_type == "trending_now":
            if hours not in (4, 24, 48, 168):
                return error(
                    "Select a Trending Now interval of 4, 24, 48 or 168 hours."
                )
            params = {
                "engine": "google.trends.trending_now",
                "geo": geo,
                "hl": hl,
                "hours": hours,
            }
        elif data_type == "autocomplete":
            params = {"engine": "google.trends.autocomplete", "q": query}
        else:
            params = {
                "engine": "google.trends.search",
                "data_type": data_type,
                "geo": geo,
                "hl": hl,
            }
            params.update(q=query, date=date_range, cat=category, tz=tz)
        return await _start(service, "scraper.google.trends", params, limit)

    return FunctionTool(google_trends)


def amazon_scrape(*, api_key=None):
    service = client(api_key).scraping

    async def amazon_scrape(
        operation: Literal["keywords", "product", "seller", "rufus"],
        url: str = "",
        keywords: str = "",
        domain: str = "com",
        zip_code: str = "",
        page: int = 1,
        limit: int = 10,
        department: str = "",
    ) -> dict:
        """Search Amazon with operation="keywords" and keywords. Use product or seller for URLs, rufus for questions."""
        inputs = {"type": operation}
        if department:
            if operation != "keywords" or not re.fullmatch(
                "[a-zA-Z0-9_-]{1,100}", department
            ):
                return error("Use an Amazon department alias with keywords only.")
            inputs["department"] = department
        if operation in ("product", "seller"):
            if not valid_url(url) or not re.fullmatch(
                r"(?:[a-z0-9-]+\.)*amazon\.[a-z]{2,3}(?:\.[a-z]{2})?",
                urlsplit(url).hostname,
            ):
                return error("Supply a public Amazon URL.")
            inputs["url"] = url
        elif operation in ("keywords", "rufus") and keywords.strip() and page > 0:
            if not re.fullmatch(
                r"(?:www\.)?(?:amazon\.)?[a-z]{2,3}(?:\.[a-z]{2})?", domain
            ):
                return error("Invalid marketplace domain.")
            suffix = domain.removeprefix("www.").removeprefix("amazon.")
            inputs.update(
                keywords=keywords,
                domain="www.amazon." + suffix if operation == "rufus" else suffix,
            )
            if operation == "keywords":
                inputs["page"] = page
        else:
            return error("Invalid Amazon operation or missing inputs.")
        if zip_code and operation != "rufus":
            inputs["zip_code"] = zip_code
        return await _start(service, "scraper.amazon", inputs, limit)

    return FunctionTool(amazon_scrape)


def tiktok_scrape(*, api_key=None):
    service = client(api_key).scraping

    async def tiktok_scrape(
        operation: str,
        identifier: str,
        region: str = "gb",
        limit: int = 10,
        cursor: str = "",
        count: int | None = None,
    ) -> dict:
        """Read a public TikTok profile (user_detail, unique_id), videos (user_work, sec_uid) or product (shop_page, product_id)."""
        choices = {
            "user_detail": ("user.detail", "unique_id"),
            "user_work": ("user.work", "sec_uid"),
            "shop_page": ("shop.page", "product_id"),
        }
        if operation not in choices or not identifier.strip():
            return error("Invalid TikTok operation or identifier.")
        suffix, key = choices[operation]
        inputs = {key: identifier}
        if cursor or count is not None:
            if operation != "user_work":
                return error("Pagination applies to user_work only.")
            if cursor:
                if not isinstance(cursor, str) or not re.fullmatch(
                    r"[0-9]{1,32}", cursor
                ):
                    return error("Use a numeric cursor string.")
                inputs["cursor"] = cursor
            if count is not None:
                if type(count) is not int or count < 1:
                    return error("Use a positive post count.")
                inputs["count"] = count
        if operation == "shop_page":
            inputs["region"] = region
        return await _start(service, "scraper.tiktok." + suffix, inputs, limit)

    return FunctionTool(tiktok_scrape)
