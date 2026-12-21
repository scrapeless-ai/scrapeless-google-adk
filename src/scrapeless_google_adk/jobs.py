import asyncio
import base64
import json
import re

from google.adk.tools import FunctionTool
from scrapeless import ScrapelessError
from scrapeless.types import AIScraperTaskRequest

from ._common import client, error, query_task, request_error, valid_id, valid_url
from .pages import public_headers, save_capture

FORMATS = {"markdown", "html", "rawHtml", "screenshot", "screenshot@fullPage", "links"}


def _options(
    formats,
    only_main_content,
    wait_ms,
    browser_country,
    timeout_ms,
    include_tags,
    exclude_tags,
    headers_json,
    session_name,
    session_ttl,
    session_recording,
):
    if (
        not formats
        or not all(f in FORMATS for f in formats)
        or not 0 <= wait_ms <= 30000
    ):
        raise ValueError("Invalid page formats or wait time.")
    options = {"formats": formats}
    if (
        type(timeout_ms) is not int
        or timeout_ms < 0
        or (timeout_ms and timeout_ms <= wait_ms)
    ):
        raise ValueError(
            "Set a positive page timeout greater than wait_ms or use 0 for the service default."
        )
    if timeout_ms:
        options["timeout"] = timeout_ms
    for field, tags in (("includeTags", include_tags), ("excludeTags", exclude_tags)):
        if tags is not None:
            if not isinstance(tags, list) or any(
                not isinstance(t, str) or not t.strip() for t in tags
            ):
                raise ValueError("Supply a list of non-empty tags.")
            options[field] = tags
    headers = public_headers(headers_json)
    if headers:
        options["headers"] = headers
    options["onlyMainContent"] = only_main_content
    if wait_ms:
        options["waitFor"] = wait_ms
    browser = {}
    if browser_country:
        if not re.fullmatch("[A-Z]{2}|ANY", browser_country):
            raise ValueError("Invalid browser country.")
        browser = {"browserOptions": {"proxyCountry": browser_country}}
    if session_name:
        if not valid_id(session_name):
            raise ValueError("Invalid crawl session name.")
        browser.setdefault("browserOptions", {})["sessionName"] = session_name
    if session_ttl is not None:
        if type(session_ttl) is not int or not 60 <= session_ttl <= 900:
            raise ValueError("Use a session duration of 60 to 900 seconds.")
        browser.setdefault("browserOptions", {})["sessionTTL"] = session_ttl
    if session_recording:
        browser.setdefault("browserOptions", {})["sessionRecording"] = True
    return options, browser


def _pages(docs, max_chars):
    pages = []
    for doc in docs:
        if not isinstance(doc, dict):
            continue
        meta = doc.get("metadata") or {}
        code = meta.get("statusCode")
        if (
            meta.get("error")
            or doc.get("error")
            or (code and not str(code).startswith("2"))
        ):
            continue
        page = {
            "url": meta.get("sourceURL") or meta.get("url") or doc.get("url"),
            "truncated": False,
        }
        for key in ("markdown", "html", "rawHtml", "screenshot", "screenshot@fullPage"):
            text = doc.get(key)
            if isinstance(text, str) and text.strip():
                if key.startswith("screenshot"):
                    if valid_url(text):
                        page[key] = text
                        continue
                    try:
                        blob = base64.b64decode(
                            text.strip().removeprefix("data:image/png;base64,"),
                            validate=True,
                        )
                        saved = save_capture(blob)
                    except (OSError, ValueError):
                        continue
                    if saved["status"] == "success":
                        page[key] = saved["artifact"]
                else:
                    page[key] = text[:max_chars]
                    page["truncated"] |= len(text) > max_chars
        links = doc.get("links")
        if isinstance(links, list) and links:
            page["links"] = links[:100]
            page["truncated"] |= len(links) > 100
        if len(page) > 2:
            pages.append(page)
    return pages


def _failure_reason(detail):
    # Only return known categories. Raw diagnostics can include private URLs.
    if isinstance(detail, str):
        message = detail.lower()
        if "parse once profile error" in message:
            return "Scrapeless could not parse the scrape profile."
        if message.startswith("all scraping engines failed"):
            return "All Scrapeless scraping engines failed."
        if message.startswith(("timeout", "timed out")):
            return "The page fetch timed out."
        if "includepaths/excludepaths" in message:
            return "The service reported a path filter exclusion."
    return None


async def _empty_job(service, task_id, *, batch=False):
    path = "scrape/batch" if batch else "crawl"
    failure = error("Job completed without usable pages.", task_id)
    # The SDK crawl error helper uses DELETE. Diagnostics must be read-only.
    try:
        report = await asyncio.to_thread(
            service.request, f"/api/v1/crawler/{path}/{task_id}/errors", "GET"
        )
    except (ScrapelessError, ValueError):
        return failure
    if not isinstance(report, dict):
        return failure
    reasons = []
    if report.get("robotsBlocked"):
        reasons.append("The service reported a robots.txt restriction.")
    entries = report.get("errors")
    if isinstance(entries, list):
        for entry in entries:
            reason = (
                _failure_reason(entry.get("error")) if isinstance(entry, dict) else None
            )
            if reason and reason not in reasons:
                reasons.append(reason)
    if reasons:
        failure["error"] += " " + " ".join(reasons)
    return failure


def crawl_start(*, api_key: str | None = None) -> FunctionTool:
    service = client(api_key).scraping_crawl.crawl

    async def crawl_start(
        url: str,
        limit: int = 3,
        max_depth: int = 0,
        include_paths: list[str] | None = None,
        exclude_paths: list[str] | None = None,
        formats: list[str] | None = None,
        only_main_content: bool = False,
        wait_ms: int = 0,
        browser_country: str = "",
        timeout_ms: int = 0,
        include_tags: list[str] | None = None,
        exclude_tags: list[str] | None = None,
        headers_json: str = "{}",
        session_name: str = "",
        session_ttl: int | None = None,
        session_recording: bool = False,
        allow_external_links: bool = False,
        allow_backward_links: bool | None = None,
        max_discovery_depth: int | None = None,
        ignore_sitemap: bool | None = None,
        deduplicate_similar_urls: bool | None = None,
        ignore_query_parameters: bool | None = None,
        regex_on_full_url: bool | None = None,
        delay: int | None = None,
    ) -> dict:
        """Start one crawl of an authorized site (1-10 pages). Save task_id for crawl_result."""
        if not valid_url(url):
            return error("Provide an authorized public HTTP or HTTPS URL.")
        if type(limit) is not int or not 1 <= limit <= 10:
            return error("limit must be an integer from 1 to 10.")
        if not 0 <= max_depth <= 20:
            return error("Invalid crawl depth.")
        try:
            options, browser = _options(
                formats or ["markdown"],
                only_main_content,
                wait_ms,
                browser_country,
                timeout_ms,
                include_tags,
                exclude_tags,
                headers_json,
                session_name,
                session_ttl,
                session_recording,
            )
        except ValueError as exc:
            return error(str(exc))
        # The SDK convenience method sends unset CrawlParams fields as null.
        # The service rejects them, so use the SDK transport with explicit fields.
        body = {
            "url": url,
            "limit": limit,
            "scrapeOptions": options,
            **browser,
        }
        for key, value in {
            "allowExternalLinks": allow_external_links,
            "allowBackwardLinks": allow_backward_links,
            "ignoreSitemap": ignore_sitemap,
            "deduplicateSimilarURLs": deduplicate_similar_urls,
            "ignoreQueryParameters": ignore_query_parameters,
            "regexOnFullURL": regex_on_full_url,
        }.items():
            if value is not None:
                if type(value) is not bool:
                    return error("Use true or false for crawl switches.")
                body[key] = value
        for key, value in (
            ("maxDiscoveryDepth", max_discovery_depth),
            ("delay", delay),
        ):
            if value is not None:
                if type(value) is not int or value < 0:
                    return error("Use nonnegative discovery depth and delay.")
                body[key] = value
        if max_depth:
            body["maxDepth"] = max_depth
        if include_paths:
            body["includePaths"] = include_paths
        if exclude_paths:
            body["excludePaths"] = exclude_paths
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

    async def crawl_result(task_id: str, max_chars: int = 3000) -> dict:
        """Check a crawl once. If pending, keep its ID. Inspect returned pages for relevance."""
        if not valid_id(task_id) or not 1 <= max_chars <= 50000:
            return error("Invalid crawl task ID or character budget.")
        try:
            job = await query_task(service.check_crawl_status, task_id)
        except ScrapelessError as exc:
            return request_error(exc, task_id)
        if job.success is False or job.error:
            return error(_failure_reason(job.error) or "Crawl failed.", task_id)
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
        pages = _pages((job.data or [])[:10], max_chars)
        if not pages:
            return {**counts, **await _empty_job(service, task_id)}
        return {"status": "success", **counts, "pages": pages}

    return FunctionTool(crawl_result)


def scrape_start(*, api_key=None):
    service = client(api_key).scraping_crawl.scrape

    async def scrape_start(
        urls: list[str],
        formats: list[str] | None = None,
        only_main_content: bool = False,
        wait_ms: int = 0,
        browser_country: str = "",
        timeout_ms: int = 0,
        include_tags: list[str] | None = None,
        exclude_tags: list[str] | None = None,
        headers_json: str = "{}",
        session_name: str = "",
        session_ttl: int | None = None,
        session_recording: bool = False,
    ) -> dict:
        """Start a single page or batch scrape for 1-10 authorized URLs. Pass batch and task_id to scrape_result."""
        if not 1 <= len(urls) <= 10 or not all(valid_url(u) for u in urls):
            return error("Supply 1-10 public URLs.")
        try:
            options, browser = _options(
                formats or ["markdown"],
                only_main_content,
                wait_ms,
                browser_country,
                timeout_ms,
                include_tags,
                exclude_tags,
                headers_json,
                session_name,
                session_ttl,
                session_recording,
            )
            batch = len(urls) > 1
            path = "/api/v1/crawler/scrape" + ("/batch" if batch else "")
            body = {"urls": urls} if batch else {"url": urls[0]}
            job = await asyncio.to_thread(
                service.request, path, "POST", {**body, **options, **browser}
            )
            if (
                not isinstance(job, dict)
                or not valid_id(job.get("id"))
                or job.get("success") is False
            ):
                return error("Scrape submission failed.")
            return {"status": "pending", "task_id": job["id"], "batch": batch}
        except ValueError as exc:
            return error(str(exc))
        except ScrapelessError as exc:
            return request_error(exc)

    return FunctionTool(scrape_start)


def scrape_result(*, api_key=None):
    service = client(api_key).scraping_crawl.scrape

    async def scrape_result(
        task_id: str, batch: bool = False, max_chars: int = 3000
    ) -> dict:
        """Retrieve a single page or batch job. Keep the original batch flag."""
        if not valid_id(task_id) or not 1 <= max_chars <= 50000:
            return error("Invalid ID or character limit.")
        fetch = (
            service.check_batch_scrape_status if batch else service.check_scrape_status
        )
        try:
            job = await query_task(fetch, task_id)
        except ScrapelessError as exc:
            return request_error(exc, task_id)
        if not isinstance(job, dict):
            return error("Scrape failed.", task_id)
        if (
            job.get("error")
            or job.get("success") is False
            or job.get("status") == "failed"
        ):
            return error(_failure_reason(job.get("error")) or "Scrape failed.", task_id)
        if job.get("status") in (
            "active",
            "queued",
            "pending",
            "scraping",
            "waiting",
            "running",
        ):
            return {"status": "pending", "batch": batch, "task_id": task_id}
        data = job.get("data")
        pages = _pages(data[:10] if isinstance(data, list) else [data], max_chars)
        if job.get("status") not in ("completed", "success"):
            return error("Missing completed pages.", task_id)
        result = {"task_id": task_id, "batch": batch}
        if batch:
            result.update(completed=job.get("completed"), total=job.get("total"))
        if not pages:
            if batch:
                return {**result, **await _empty_job(service, task_id, batch=True)}
            return error("Scrape completed without a usable page.", task_id)
        if batch and type(result["total"]) is int and len(pages) < result["total"]:
            result["partial"] = True
        return {"status": "success", **result, "pages": pages}

    return FunctionTool(scrape_result)


def crawl_cancel(*, api_key=None):
    service = client(api_key).scraping_crawl.crawl

    async def crawl_cancel(task_id: str) -> dict:
        """Cancel the specified website crawl only on explicit request."""
        if not valid_id(task_id):
            return error("Invalid crawl task ID.")
        try:
            r = await asyncio.to_thread(service.cancel_crawl, task_id)
        except ScrapelessError as exc:
            return request_error(exc, task_id)
        if (
            not isinstance(r, dict)
            or r.get("error")
            or r.get("success") is False
            or not (
                r.get("status") in ("cancelled", "canceled")
                or (r.get("status") is None and r.get("success") is True)
            )
        ):
            return error("Cancellation not confirmed.", task_id)
        return {"status": "success", "task_id": task_id, "cancelled": True}

    return FunctionTool(crawl_cancel)


ENGINES = {
    "chatgpt": "chatgpt",
    "gemini": "gemini",
    "perplexity": "perplexity",
    "copilot": "copilot",
    "google_ai_mode": "aimode",
    "google_ai_overview": "overview",
    "grok": "grok",
    "alexa": "alexa",
    "bing_ai_mode": "bingaimode",
    "meta_ai": "meta",
}


def _ai_response(response: dict, task_id: str | None = None, *, save_raw=False) -> dict:
    result = _ai_summary(response, task_id)
    if (
        save_raw
        and isinstance(response, dict)
        and (task_id is None or response.get("task_id") in (None, task_id))
        and result["status"] != "pending"
    ):
        try:
            saved = save_capture(
                json.dumps(response, ensure_ascii=False).encode(), "json"
            )
            result["raw_artifact"] = saved["artifact"]
        except (OSError, TypeError, ValueError):
            result["raw_save_error"] = "Could not save the complete AI response."
    return result


def _ai_summary(response: dict, task_id: str | None = None) -> dict:
    if not isinstance(response, dict):
        return error("Invalid AI Scraper response.", task_id)
    if task_id and response.get("task_id") not in (None, task_id):
        return error("Unexpected AI Scraper task ID.", task_id)
    task_id = task_id or response.get("task_id")
    if not valid_id(task_id):
        return error("Missing or invalid AI Scraper task ID.")
    if response.get("status") in {"pending", "running", "queued"}:
        return {"status": "pending", "task_id": task_id}
    result = response.get("task_result")
    text = None
    if (
        isinstance(result, dict)
        and not result.get("error")
        and result.get("status") not in ("failed", "error")
        and result.get("success") is not False
        and result.get("completed") is not False
    ):
        for field in (
            "result_text",
            "content_md",
            "full_response",
            "md_text",
            "content",
            "raw_response",
            "raw_text",
            "content_raw",
        ):
            if isinstance(result.get(field), str) and result[field].strip():
                text = result[field]
                break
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
        **{
            k: result[k][:5]
            for k in ("sources", "references", "citations", "products", "shopping")
            if isinstance(result.get(k), list) and result[k]
        },
    }


def ai_scraper_start(
    *,
    api_key: str | None = None,
    webhook_url: str | None = None,
    save_raw: bool = False,
) -> FunctionTool:
    service = client(api_key).ai_scraper

    if webhook_url and (
        not valid_url(webhook_url) or not webhook_url.startswith("https://")
    ):
        raise ValueError("Configure a trusted HTTPS webhook.")

    async def ai_scraper_start(
        prompt: str,
        engine: str = "chatgpt",
        country: str = "US",
        web_search: bool = False,
        shopping: bool = False,
        mode: str = "",
        location: str = "",
    ) -> dict:
        """Use AI Scraper for chatgpt, gemini, perplexity, copilot, google_ai_mode, google_ai_overview, grok, alexa, bing_ai_mode or meta_ai. Follow pending with ai_scraper_result."""
        if not isinstance(prompt, str) or not prompt.strip():
            return error("A non-empty prompt is required.")
        if engine not in ENGINES or not re.fullmatch("[a-zA-Z]{2}", country):
            return error("Invalid AI engine or country.")
        inputs = {"prompt": prompt, "country": country.upper()}
        if engine in ("chatgpt", "perplexity"):
            inputs["web_search"] = web_search
        elif web_search:
            return error("This engine does not support web_search.")
        if engine in ("chatgpt", "gemini", "google_ai_mode", "google_ai_overview"):
            inputs["shopping"] = shopping
        elif shopping:
            return error("This engine does not support shopping.")
        if mode or engine == "copilot":
            allowed = {
                "copilot": ["search", "smart", "chat", "reasoning", "study"],
                "grok": ["MODEL_MODE_FAST", "MODEL_MODE_EXPERT", "MODEL_MODE_AUTO"],
            }
            if (mode or "chat") not in allowed.get(engine, []):
                return error("Unsupported mode for this engine.")
            inputs["mode"] = mode or "chat"
        if location:
            if engine not in ("google_ai_mode", "google_ai_overview"):
                return error("Unsupported location option.")
            inputs["location"] = location
        request = AIScraperTaskRequest(
            actor="scraper." + ENGINES[engine],
            input=inputs,
            webhook={"url": webhook_url} if webhook_url else None,
        )
        try:
            return _ai_response(
                await asyncio.to_thread(service.create_task, request), save_raw=save_raw
            )
        except ScrapelessError as exc:
            return request_error(exc)

    return FunctionTool(ai_scraper_start)


def ai_scraper_result(
    *, api_key: str | None = None, save_raw: bool = False
) -> FunctionTool:
    service = client(api_key).ai_scraper

    async def ai_scraper_result(task_id: str) -> dict:
        """Check one AI Scraper task by ID. Treat its answer as generated text."""
        if not valid_id(task_id):
            return error("Invalid AI Scraper task ID.")
        try:
            return _ai_response(
                await query_task(service.get_task_result, task_id),
                task_id,
                save_raw=save_raw,
            )
        except ScrapelessError as exc:
            return request_error(exc, task_id)

    return FunctionTool(ai_scraper_result)
