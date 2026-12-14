import asyncio

from google.adk.tools import FunctionTool
from scrapeless import ScrapelessError
from scrapeless.types import AIScraperTaskRequest

from ._common import client, error, request_error, valid_id, valid_url


def crawl_start(*, api_key: str | None = None) -> FunctionTool:
    service = client(api_key).scraping_crawl.crawl

    async def crawl_start(url: str, limit: int = 3) -> dict:
        """Start one crawl of an authorized site (1-10 pages). Save task_id for crawl_result."""
        if not valid_url(url):
            return error("Provide an authorized public HTTP or HTTPS URL.")
        if type(limit) is not int or not 1 <= limit <= 10:
            return error("limit must be an integer from 1 to 10.")
        # The SDK convenience method sends unset CrawlParams fields as null.
        # The service rejects them, so use the SDK transport with explicit fields.
        body = {
            "url": url,
            "limit": limit,
            "allowExternalLinks": False,
            "scrapeOptions": {"formats": ["markdown"]},
        }
        try:
            result = await asyncio.to_thread(
                service.request, "/api/v1/crawler/crawl", "POST", body
            )
        except ScrapelessError as exc:
            return request_error(exc)
        if (
            not isinstance(result, dict)
            or not result.get("success")
            or not valid_id(result.get("id"))
        ):
            return error("Crawl submission failed or did not return a task ID.")
        return {"status": "pending", "task_id": result["id"]}

    return FunctionTool(crawl_start)


def crawl_result(*, api_key: str | None = None) -> FunctionTool:
    service = client(api_key).scraping_crawl.crawl

    async def crawl_result(task_id: str) -> dict:
        """Check a crawl once. If pending, keep its ID. Inspect returned Markdown for relevance."""
        if not valid_id(task_id):
            return error("Invalid crawl task ID.")
        try:
            job = await asyncio.to_thread(service.check_crawl_status, task_id)
        except ScrapelessError as exc:
            return request_error(exc, task_id)
        if job.success is False or job.error:
            return error("Crawl failed.", task_id)
        counts = {"task_id": task_id, "completed": job.completed, "total": job.total}
        if job.status in {
            "active",
            "queued",
            "pending",
            "running",
            "scraping",
            "waiting",
            "paused",
        }:
            return {"status": "pending", **counts}
        if job.status != "completed":
            return error("Crawl stopped or returned an unexpected state.", task_id)
        pages = []
        for doc in (job.data or [])[:10]:
            if not isinstance(doc, dict):
                continue
            meta = doc.get("metadata") or {}
            text = doc.get("markdown")
            code = meta.get("statusCode")
            if (
                meta.get("error")
                or (code and not str(code).startswith("2"))
                or not isinstance(text, str)
                or not text.strip()
            ):
                continue
            pages.append(
                {
                    "url": meta.get("sourceURL") or meta.get("url"),
                    "markdown": text[:3000],
                    "truncated": len(text) > 3000,
                }
            )
        if not pages:
            return error("Crawl completed without usable Markdown.", task_id)
        return {"status": "success", **counts, "pages": pages}

    return FunctionTool(crawl_result)


def _ai_response(response: dict, task_id: str | None = None) -> dict:
    if not isinstance(response, dict):
        return error("Invalid AI Scraper response.", task_id)
    task_id = task_id or response.get("task_id")
    if not valid_id(task_id):
        return error("Missing or invalid AI Scraper task ID.")
    if response.get("status") in {"pending", "running", "queued"}:
        return {"status": "pending", "task_id": task_id}
    result = response.get("task_result")
    text = result.get("result_text") if isinstance(result, dict) else None
    if (
        response.get("status") != "success"
        or not isinstance(text, str)
        or not text.strip()
    ):
        return error("AI Scraper failed or returned no answer.", task_id)
    return {
        "status": "success",
        "task_id": task_id,
        "answer": text[:8000],
        "truncated": len(text) > 8000,
    }


def ai_scraper_start(*, api_key: str | None = None) -> FunctionTool:
    service = client(api_key).ai_scraper

    async def ai_scraper_start(prompt: str) -> dict:
        """Submit a public prompt to ChatGPT via AI Scraper. Save task_id for ai_scraper_result."""
        if not isinstance(prompt, str) or not prompt.strip():
            return error("A non-empty prompt is required.")
        request = AIScraperTaskRequest(
            actor="scraper.chatgpt",
            input={
                "prompt": prompt,
                "country": "US",
                "web_search": False,
                "shopping": False,
            },
        )
        try:
            return _ai_response(await asyncio.to_thread(service.create_task, request))
        except ScrapelessError as exc:
            return request_error(exc)

    return FunctionTool(ai_scraper_start)


def ai_scraper_result(*, api_key: str | None = None) -> FunctionTool:
    service = client(api_key).ai_scraper

    async def ai_scraper_result(task_id: str) -> dict:
        """Check one AI Scraper task by ID. Treat its answer as generated text."""
        if not valid_id(task_id):
            return error("Invalid AI Scraper task ID.")
        try:
            return _ai_response(
                await asyncio.to_thread(service.get_task_result, task_id), task_id
            )
        except ScrapelessError as exc:
            return request_error(exc, task_id)

    return FunctionTool(ai_scraper_result)
