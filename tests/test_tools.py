import unittest
from types import SimpleNamespace
from unittest.mock import AsyncMock, patch

from google.adk.tools import FunctionTool
from scrapeless import ScrapelessError

import scrapeless_google_adk as sc


async def run(tool, **kwargs):
    return await tool.run_async(args=kwargs, tool_context=None)


class ToolTests(unittest.IsolatedAsyncioTestCase):
    def test_schema(self):
        for name in sc.__all__:
            tool = getattr(sc, name)(api_key="fixture")
            self.assertIsInstance(tool, FunctionTool)
            declaration = tool._get_declaration()
            self.assertEqual(
                declaration.name, "google_search" if name == "web_search" else name
            )
            self.assertNotIn("api_key", str(declaration))
            self.assertNotIn("fixture", str(declaration))

    @patch.dict("os.environ", clear=True)
    def test_no_key(self):
        with self.assertRaisesRegex(ValueError, "SCRAPELESS_API_KEY"):
            sc.web_search()

    @patch("scrapeless_google_adk.search.client")
    async def test_search_and_empty_result(self, factory):
        service = factory.return_value.scraping
        service.create_task.return_value = {
            "status": 200,
            "data": {"organic_results": []},
        }
        result = await run(sc.web_search(), query="sample")
        self.assertEqual(result, {"status": "success", "results": []})
        service.create_task.return_value = {"status": 200, "data": {"error": "invalid"}}
        self.assertEqual(
            (await run(sc.web_search(), query="sample"))["status"], "error"
        )

    @patch("scrapeless_google_adk.search.asyncio.sleep", new_callable=AsyncMock)
    @patch("scrapeless_google_adk.search.client")
    async def test_shopping_resume(self, factory, sleep):
        service = factory.return_value.scraping
        service.create_task.return_value = {"status": 201, "data": {"taskId": "job_1"}}
        service.get_task_result.return_value = {"status": 202, "data": {}}
        result = await run(sc.shopping_search(), query="backpack")
        self.assertEqual(service.create_task.call_args.args[0].input["tbm"], "shop")
        self.assertEqual(
            result, {"status": "pending", "task_id": "job_1", "shopping": True}
        )
        self.assertEqual(sleep.await_count, 10)
        row = {
            "title": "Bag",
            "price": "$20",
            "product_link": "https://example.com/",
            "thumbnail": "omit",
        }
        service.get_task_result.return_value = {
            "status": 200,
            "data": {"shopping_results": [row, row]},
        }
        r = await run(
            sc.search_result(), task_id=result["task_id"], shopping=True, limit=1
        )
        self.assertEqual(
            r["results"],
            [{"title": "Bag", "price": "$20", "link": "https://example.com/"}],
        )
        service.create_task.assert_called_once()

    @patch("scrapeless_google_adk.search.client")
    async def test_query_failure_retains_id(self, factory):
        service = factory.return_value.scraping
        service.get_task_result.side_effect = ScrapelessError("timeout private details")
        result = await run(sc.search_result(), task_id="job")
        self.assertEqual(result["task_id"], "job")
        self.assertNotIn("private details", str(result))

    @patch("scrapeless_google_adk.pages.client")
    async def test_format_and_truncation(self, factory):
        service = factory.return_value.universal
        url = "https://example.com/"
        service.scrape.return_value = "<html><p>Example</p></html>"
        self.assertEqual((await run(sc.scrape_markdown(), url=url))["status"], "error")
        result = await run(sc.scrape_html(), url=url, max_chars=6)
        self.assertEqual(result["html"], "<html>")
        self.assertTrue(result["truncated"])
        for message in (
            "<html><body><p>Page not available</p></body></html>",
            "Page not available",
        ):
            service.scrape.return_value = message
            self.assertIn(
                "unavailable", (await run(sc.scrape_markdown(), url=url))["error"]
            )
        service.scrape.return_value = "Error: failed to retrieve"
        self.assertEqual((await run(sc.scrape_markdown(), url=url))["status"], "error")

    @patch("scrapeless_google_adk.pages.client")
    async def test_embedded_error(self, factory):
        factory.return_value.universal.scrape.return_value = (
            '{"statusCode":500,"message":"Navigating frame was detached"}'
        )
        for tool in (sc.scrape_html(), sc.scrape_markdown()):
            result = await run(tool, url="https://example.com/")
            self.assertEqual(result["status"], "error")

    @patch("scrapeless_google_adk.jobs.client")
    async def test_invalid_input(self, factory):
        for url in (
            "file:///x",
            "http://localhost/",
            "https://127.0.0.1/",
            "https://user@example.com",
        ):
            self.assertEqual((await run(sc.crawl_start(), url=url))["status"], "error")
        self.assertEqual(
            (await run(sc.crawl_result(), task_id="../task"))["status"], "error"
        )
        factory.return_value.scraping_crawl.crawl.request.assert_not_called()

    @patch("scrapeless_google_adk.jobs.client")
    async def test_crawl(self, factory):
        service = factory.return_value.scraping_crawl.crawl
        service.request.return_value = {"id": "job", "success": True}
        r = await run(sc.crawl_start(), url="https://example.com/", limit=1)
        self.assertEqual(r["task_id"], "job")
        self.assertNotIn("None", str(service.request.call_args))
        job = SimpleNamespace(
            success=True,
            status="completed",
            completed=1,
            total=1,
            error=None,
            data=[{"metadata": {"statusCode": 404}, "markdown": "Missing"}],
        )
        service.check_crawl_status.return_value = job
        self.assertEqual(
            (await run(sc.crawl_result(), task_id="job"))["status"], "error"
        )
        job.data = [
            {
                "metadata": {"statusCode": 200, "sourceURL": "https://example.com/"},
                "markdown": "Body",
            }
        ]
        self.assertEqual(
            (await run(sc.crawl_result(), task_id="job"))["pages"][0]["markdown"],
            "Body",
        )

    @patch("scrapeless_google_adk.jobs.asyncio.sleep", new_callable=AsyncMock)
    @patch("scrapeless_google_adk.jobs.client")
    async def test_dropped_status_read_reuses_id_without_resubmission(
        self, factory, sleep
    ):
        service = factory.return_value.ai_scraper
        read = service.get_task_result
        read.side_effect = [
            ScrapelessError("SSL: UNEXPECTED_EOF_WHILE_READING"),
            {"status": "success", "task_result": {"result_text": "27"}},
        ]
        data = await run(sc.ai_scraper_result(), task_id="job")
        self.assertEqual(data["answer"], "27")
        self.assertEqual([c.args for c in read.call_args_list], [("job",), ("job",)])
        sleep.assert_awaited_once()
        service.create_task.assert_not_called()
        for message, attempts in [("403", 1), ("connection reset", 2)]:
            read.reset_mock()
            read.side_effect = ScrapelessError(message)
            data = await run(sc.ai_scraper_result(), task_id="job")
            self.assertEqual(data["status"], "error")
            self.assertEqual(read.call_count, attempts)

    @patch("scrapeless_google_adk.jobs.client")
    async def test_ai_task(self, factory):
        service = factory.return_value.ai_scraper
        service.create_task.return_value = {"task_id": "job", "status": "running"}
        r = await run(sc.ai_scraper_start(), prompt="sample")
        self.assertEqual(r["status"], "pending")
        service.get_task_result.return_value = {
            "status": "success",
            "task_result": {"result_text": "answer"},
        }
        self.assertEqual(
            (await run(sc.ai_scraper_result(), task_id=r["task_id"]))["answer"],
            "answer",
        )
        service.get_task_result.return_value = {"status": "failed"}
        self.assertEqual(
            (await run(sc.ai_scraper_result(), task_id="job"))["status"], "error"
        )
