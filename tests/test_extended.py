import base64
import json
import os
import unittest
from datetime import UTC, datetime
from importlib.util import find_spec
from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace as NS
from unittest.mock import AsyncMock, patch

import scrapeless_google_adk as sc
from scrapeless_google_adk import jobs, platform, sources
from scrapeless_google_adk._common import client


async def call(tool, **args):
    return await tool.run_async(args=args, tool_context=None)


class ExpandedTools(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.enterContext(
            patch.dict(os.environ, {"SCRAPELESS_API_KEY": "test-key"}, clear=True)
        )

    @patch("scrapeless_google_adk.sources.client")
    async def test_source_dispatch(self, factory):
        start = factory.return_value.scraping.create_task
        start.return_value = {"status": 201, "data": {"taskId": "job"}}
        direct = factory.return_value.scraping.request
        direct.return_value = start.return_value
        for mode, code in sources.MODES.items():
            r = await call(
                sc.google_vertical(),
                mode=mode,
                query="news",
                location="Boston",
                start=10,
            )
            self.assertEqual(r, {"status": "pending", "task_id": "job", "limit": 10})
            self.assertEqual(
                (
                    direct.call_args.args[2]["input"]
                    if mode == "web"
                    else start.call_args.args[0].input
                )["tbm"],
                code,
            )
        for kind in sources.TREND_TYPES:
            r = await call(sc.google_trends(), query="coffee", data_type=kind)
            self.assertEqual(r["limit"], 60)
            req = start.call_args.args[0]
            engine = kind if kind in ("autocomplete", "trending_now") else "search"
            self.assertEqual(req.input["engine"], "google.trends." + engine)
            self.assertEqual("data_type" in req.input, engine == "search")
        for op, field in (
            ("shop_page", "product_id"),
            ("user_detail", "unique_id"),
            ("user_work", "sec_uid"),
        ):
            await call(sc.tiktok_scrape(), operation=op, identifier="abc")
            self.assertEqual(
                (
                    direct.call_args.args[2]["input"]
                    if op == "shop_page"
                    else start.call_args.args[0].input
                )[field],
                "abc",
            )
        for op in ("keywords", "rufus", "product", "seller"):
            await call(
                sc.amazon_scrape(),
                operation=op,
                url="https://www.amazon.com/dp/EXAMPLE",
                keywords="coffee",
            )
            self.assertEqual(start.call_args.args[0].input["type"], op)
        start.reset_mock()
        for url in (
            "https://amazon.com.example.com/",
            "file:///etc",
            "https://127.0.0.1",
        ):
            self.assertEqual(
                (await call(sc.amazon_scrape(), operation="product", url=url))[
                    "status"
                ],
                "error",
            )
        start.assert_not_called()

    @patch("scrapeless_google_adk.sources.client")
    async def test_source_status_and_response_budget(self, factory):
        fetch = factory.return_value.scraping.get_task_result
        for data in (
            {"result": {"error": "failure"}},
            {"taskId": "unrelated", "result": [1]},
            {"result": []},
            {"code": 15002},
            {"metadata": {"k": "v"}},
        ):
            fetch.return_value = {"status": 200, "data": data}
            self.assertEqual(
                (await call(sc.source_result(), task_id="one"))["status"], "error"
            )
        fetch.return_value = {
            "status": 200,
            "data": {
                "result": {"rows": ["a" * 1500] * 50},
                "headers": {"token": "secret"},
            },
        }
        r = await call(sc.source_result(), task_id="one", limit=50)
        self.assertTrue(r["truncated"])
        self.assertNotIn("secret", str(r))
        self.assertLess(len(json.dumps(r["data"])), 24100)
        self.assertIsInstance(r["data"]["result"]["rows"], list)
        factory.return_value.scraping.create_task.assert_not_called()

    @patch("scrapeless_google_adk.jobs.client")
    async def test_ai_engines_and_callbacks(self, factory):
        service = factory.return_value.ai_scraper
        service.create_task.return_value = {"status": "pending", "task_id": "id"}
        for engine, actor in jobs.ENGINES.items():
            tool = sc.ai_scraper_start(webhook_url="https://example.com/hook")
            result = await call(tool, prompt="test", engine=engine)
            self.assertEqual(result["task_id"], "id")
            req = service.create_task.call_args.args[0]
            self.assertEqual(req.actor, "scraper." + actor)
            self.assertEqual(req.webhook, {"url": "https://example.com/hook"})
            self.assertNotIn("webhook_url", str(tool._get_declaration()))
        with self.assertRaises(ValueError):
            sc.ai_scraper_start(webhook_url="http://localhost/")
        service.create_task.reset_mock()
        self.assertEqual(
            (
                await call(
                    sc.ai_scraper_start(), prompt="test", engine="alexa", shopping=True
                )
            )["status"],
            "error",
        )
        service.create_task.assert_not_called()
        for key in ("content_md", "full_response", "md_text", "content", "result_text"):
            service.get_task_result.return_value = {
                "status": "success",
                "task_id": "id",
                "task_result": {key: "response"},
            }
            self.assertEqual(
                (await call(sc.ai_scraper_result(), task_id="id"))["answer"], "response"
            )
        self.assertEqual(
            (await call(sc.ai_scraper_result(), task_id="other"))["status"], "error"
        )

    @patch("scrapeless_google_adk.jobs.client")
    async def test_scrape_batch_and_cancellation(self, factory):
        service = factory.return_value.scraping_crawl
        urls = ["https://example.org/", "https://example.com/"]
        service.scrape.request.return_value = {"id": "A", "success": True}
        for count in (1, 2):
            r = await call(
                sc.scrape_start(),
                urls=urls[:count],
                formats=["html", "links"],
                wait_ms=50,
            )
            self.assertEqual(r["batch"], count == 2)
            path, method, body = service.scrape.request.call_args.args
            self.assertEqual(path.endswith("/batch"), count == 2)
            self.assertEqual(body["waitFor"], 50)
            self.assertEqual(method, "POST")
        service.scrape.check_batch_scrape_status.return_value = {
            "status": "completed",
            "data": [
                {"html": "<p>ok</p>", "url": urls[0]},
                {"error": "bad", "html": "invalid"},
            ],
        }
        r = await call(sc.scrape_result(), task_id="A", batch=True)
        self.assertEqual(len(r["pages"]), 1)
        service.crawl.request.return_value = {"id": "B", "success": True}
        await call(
            sc.crawl_start(),
            url=urls[0],
            include_paths=["/news"],
            max_depth=2,
            browser_country="US",
        )
        self.assertEqual(service.crawl.request.call_args.args[2]["maxDepth"], 2)
        service.crawl.cancel_crawl.return_value = {"success": True}
        self.assertTrue((await call(sc.crawl_cancel(), task_id="B"))["cancelled"])
        self.assertEqual(
            (await call(sc.crawl_cancel(), task_id="../B"))["status"], "error"
        )
        service.crawl.cancel_crawl.assert_called_once_with("B")

    @patch("scrapeless_google_adk.pages.client")
    async def test_page_validation_and_private_artifacts(self, factory):
        fetch = factory.return_value.universal.scrape
        url = "https://www.google.com/maps/"
        self.assertEqual(
            (
                await call(
                    sc.google_page(), url="https://www.google.com.example.org/maps/"
                )
            )["status"],
            "error",
        )
        self.assertEqual(
            (
                await call(
                    sc.scrape_html(), url=url, headers_json='{"Authorization":"token"}'
                )
            )["status"],
            "error",
        )
        fetch.assert_not_called()
        fetch.return_value = "Before you continue to Google"
        self.assertEqual((await call(sc.google_page(), url=url))["status"], "error")
        folder = self.enterContext(TemporaryDirectory())
        os.environ["SCRAPELESS_ARTIFACT_DIR"] = folder
        png = b"\x89PNG\r\n\x1a\nexample"
        fetch.return_value = base64.b64encode(png).decode()
        r = await call(sc.scrape_screenshot(), url=url)
        file = Path(folder) / r["artifact"]
        self.assertEqual(file.read_bytes(), png)
        self.assertEqual(file.stat().st_mode & 0o077, 0)
        self.assertNotIn(
            fetch.return_value,
            str(jobs._pages([{"screenshot": fetch.return_value}], 5)),
        )

    @patch("scrapeless_google_adk.browser.Browser.connect", new_callable=AsyncMock)
    async def test_browser_sessions_do_not_cross_users(self, connect):
        browser = sc.browser_session()

        async def action(user, what):
            return await browser.run_async(
                args={"action": what},
                tool_context=NS(session=NS(id="same", app_name="app", user_id=user)),
            )

        self.assertEqual((await action("a", "open"))["status"], "success")
        self.assertEqual((await action("b", "close"))["status"], "error")
        await browser.close_session("app", "a", "same")
        self.assertEqual((await action("a", "close"))["status"], "error")
        connect.side_effect = RuntimeError("sensitive connection")
        self.assertNotIn("sensitive", str(await action("b", "open")))

    async def test_proxy_credentials_stay_local(self):
        for kind in ("residential", "isp", "datacenter", "ipv6"):
            prefix = "SCRAPELESS_PROXY_" + kind.upper() + "_"
            os.environ.update(
                {
                    prefix + "USERNAME": "test",
                    prefix + "PASSWORD": "very:secret",
                    prefix + "GATEWAY": "example.org:8080",
                }
            )
            r = await call(sc.proxy_config(), kind=kind)
            self.assertFalse(r["network_tested"])
            self.assertNotIn("secret", str(r))
        self.assertIn(
            "country_US-state_CA-city_LA-r_5m-s_demo",
            platform.proxy_url("residential", "us", "CA", "LA", 5, "demo"),
        )

    @patch("scrapeless.services.base.BaseService.request")
    @patch("scrapeless_google_adk.platform._object")
    async def test_account_sdk_dispatch_and_denial(self, object_call, request):
        request.return_value = {"data": {"name": "demo", "password": "secret"}}
        object_call.return_value = {"uploaded": True}
        ops = platform._operations(client("test-key"), {})
        self.assertEqual(len(ops), 52)
        disabled = sc.account_action()
        self.assertEqual(
            (await call(disabled, operation="dataset.delete"))["status"], "error"
        )
        request.assert_not_called()
        tool = sc.account_action(allowed=ops)
        params = json.dumps(
            {
                "id": "abc",
                "key": "key",
                "run_id": "run",
                "name": "demo",
                "build_id": "build",
                "input": {},
                "value": "hello",
                "items": [],
                "keys": ["key"],
                "object_id": "obj",
                "text": "text",
                "actor_id": "act",
                "deadline": "2030-01-01T00:00:00Z",
                "payload": "data",
                "message_id": "msg",
            }
        )
        os.environ["SCRAPELESS_ARTIFACT_DIR"] = self.enterContext(TemporaryDirectory())
        for op in ops:
            if op.startswith("extension."):
                continue  # Covered separately with real multipart encoding and local ZIP fixtures.
            if op.startswith("session."):
                request.return_value = {
                    "status": 200,
                    "data": {
                        "code": 200,
                        "data": "https://example.org/?token=secret"
                        if op == "session.live"
                        else [{"taskId": "a", "secret": "secret"}],
                    },
                }
            else:
                request.return_value = {"data": {"name": "demo", "password": "secret"}}
            with self.subTest(operation=op):
                r = await call(tool, operation=op, parameters_json=params)
                self.assertEqual(r["status"], "success")
                self.assertNotIn("secret", str(r))
        self.assertEqual(
            (
                await call(
                    tool, operation="profile.delete", parameters_json='{"id":"../abc"}'
                )
            )["status"],
            "error",
        )

    def test_status_codes_are_not_taken_from_job_ids(self):
        from scrapeless import ScrapelessError

        from scrapeless_google_adk._common import request_error

        message = request_error(ScrapelessError("GET /403abc failed with status 400"))[
            "error"
        ]
        self.assertNotIn("API key", message)
        self.assertIn(
            "503", request_error(ScrapelessError("failed with status 503"))["error"]
        )

    async def test_agent_authorization(self):
        from scrapeless_google_adk.research_agent import _check_url, make_tools

        def check(name, args, message):
            return _check_url(
                NS(name=name), args, NS(user_content=NS(parts=[NS(text=message)]))
            )

        self.assertEqual(len(make_tools()), 21)
        os.environ["SCRAPELESS_ACCOUNT_ACTIONS"] = "profile.list"
        self.assertEqual(len(make_tools()), 22)
        args = {"operation": "dataset.delete", "parameters_json": '{"id":"x"}'}
        self.assertIsNone(check("account_action", args, 'dataset.delete {"id": "x"}'))
        self.assertIsNotNone(check("account_action", args, 'dataset.delete {"id":"y"}'))
        self.assertIsNotNone(
            check("crawl_cancel", {"task_id": "abc"}, "cancel abc-123")
        )
        self.assertIsNotNone(check("browser_session", {"action": "fill"}, "fill"))
        self.assertIsNotNone(
            check(
                "scrape_start",
                {"urls": ["https://example.com/", "https://example.org/"]},
                "read https://example.com/",
            )
        )

    @unittest.skipUnless(find_spec("svix"), "optional webhook extra")
    def test_webhook_integrity(self):
        from svix.webhooks import Webhook, WebhookVerificationError

        secret = "whsec_" + base64.b64encode(b"example-signing-secret").decode()
        now = datetime.now(UTC)
        body = '{"message":"ok"}'
        headers = {
            "svix-id": "msg_123",
            "svix-timestamp": str(int(now.timestamp())),
            "svix-signature": Webhook(secret).sign("msg_123", now, body),
        }
        self.assertEqual(
            platform.verify_webhook(body.encode(), headers, secret), {"message": "ok"}
        )
        with self.assertRaises(WebhookVerificationError):
            platform.verify_webhook(b"{}", headers, secret)
