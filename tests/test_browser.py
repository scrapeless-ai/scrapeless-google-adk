import json
import os
import unittest
import zipfile
from importlib.util import find_spec
from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace as NS
from unittest.mock import AsyncMock, Mock, patch
from urllib.parse import parse_qs, urlsplit

import scrapeless_google_adk as sc
from scrapeless_google_adk import browser_support
from scrapeless_google_adk.browser import Browser


async def run(tool, **args):
    return await tool.run_async(args=args, tool_context=None)


class BrowserTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.folder = Path(self.enterContext(TemporaryDirectory()))
        self.enterContext(
            patch.dict(
                os.environ,
                {
                    "SCRAPELESS_API_KEY": "private-key",
                    "SCRAPELESS_ARTIFACT_DIR": str(self.folder),
                },
                clear=True,
            )
        )

    def mock_browser(self):
        pw = self.enterContext(patch("playwright.async_api.async_playwright"))
        driver = Mock(stop=AsyncMock())
        pw.return_value.start = AsyncMock(return_value=driver)
        ctx = Mock(new_page=AsyncMock(return_value=Mock()))
        connection = Mock(contexts=[ctx], close=AsyncMock())
        driver.chromium.connect_over_cdp = AsyncMock(return_value=connection)
        return driver, connection, ctx

    @unittest.skipUnless(find_spec("playwright"), "optional browser extra")
    async def test_browser_v2_options(self):
        driver, connection, ctx = self.mock_browser()
        fp = {
            "screen": {"width": 1200, "height": 900},
            "localization": {"timezone": "America/Chicago"},
        }
        b = sc.browser_session(
            fingerprints={"desktop": fp}, allowed_extensions=["ext1", "ext2"]
        )
        result = await run(
            b,
            action="open",
            ttl=240,
            extension_ids=["ext1", "ext2"],
            profile_id="profile",
            persist_profile=True,
            record=True,
            fingerprint="desktop",
            country="us",
        )
        self.assertEqual(result["status"], "success")
        options = parse_qs(
            urlsplit(driver.chromium.connect_over_cdp.await_args.args[0]).query
        )
        self.assertEqual(options["proxyCountry"], ["US"])
        self.assertNotIn("proxyURL", options)
        self.assertEqual(options["extensionIds"], ["ext1,ext2"])
        self.assertEqual(options["sessionTTL"], ["240"])
        self.assertEqual(options["profilePersist"], ["true"])
        self.assertEqual(options["sessionRecording"], ["true"])
        self.assertEqual(json.loads(options["fingerprint"][0]), fp)
        self.assertNotIn("private-key", str(result))
        ctx.new_page.assert_awaited_once()
        await run(b, action="close")
        connection.close.assert_awaited_once()

    @unittest.skipUnless(find_spec("playwright"), "optional browser extra")
    async def test_open_failure_closes_session(self):
        driver, connection, ctx = self.mock_browser()
        ctx.new_page.side_effect = RuntimeError("private-key")
        b = sc.browser_session()
        result = await run(b, action="open")
        self.assertEqual(result["status"], "error")
        self.assertNotIn("private-key", str(result))
        self.assertEqual((await run(b, action="text"))["status"], "error")
        connection.close.assert_awaited_once()
        driver.stop.assert_awaited_once()

    @patch("scrapeless_google_adk.browser.Browser.connect", new_callable=AsyncMock)
    async def test_browser_opt_in(self, connect):
        b = sc.browser_session()
        for args in [
            {"ttl": 59},
            {"ttl": 901},
            {"ttl": True},
            {"local_trace": True},
            {"extension_ids": ["x"]},
            {"fingerprint": "unknown"},
            {"persist_profile": True},
        ]:
            self.assertEqual((await run(b, action="open", **args))["status"], "error")
        connect.assert_not_awaited()
        with self.assertRaises(ValueError):
            sc.browser_session(fingerprints={"bad": {"args": {"--example": "a"}}})
        with self.assertRaises(ValueError):
            sc.browser_session(
                fingerprints={"bad": {"screen": {"width": -1, "height": 480}}}
            )

    @patch("scrapeless_google_adk.browser_support.requests.get")
    def test_private_live_link_matches_only_own_session(self, get):
        listing = Mock(status_code=200)
        listing.json.return_value = {
            "code": 200,
            "data": [
                {"taskId": "other", "metadata": {"session_name": "someone"}},
                {"taskId": "mine", "metadata": {"session_name": "one"}},
            ],
        }
        live = Mock(status_code=200)
        live.json.return_value = {
            "code": 200,
            "data": "https://example.org/?token=secret",
        }
        get.side_effect = [listing, live, listing]
        result = browser_support.live_view("key", "one")
        self.assertTrue(get.call_args.args[0].endswith("/mine/live"))
        self.assertNotIn("secret", str(result))
        self.assertEqual((self.folder / result["artifact"]).stat().st_mode & 0o077, 0)
        with self.assertRaises(ValueError):
            browser_support.live_view("key", "nobody")

    @patch(
        "scrapeless_google_adk.browser.live_view",
        return_value={"status": "success", "artifact": "private.txt"},
    )
    async def test_mfa_uses_host_only_approval(self, live):
        async def opened(browser, *a, **kw):
            browser.page = Mock()

        with (
            patch.object(Browser, "connect", opened),
            patch.object(Browser, "signal", new_callable=AsyncMock) as signal,
        ):
            tool = sc.browser_session(allow_mfa=True)
            await run(tool, action="open")
            await run(tool, action="mfa")
            self.assertEqual((await run(tool, action="text"))["status"], "error")
            self.assertFalse(await tool.confirm_mfa("wrong", "user", "session"))
            signal.return_value = {"status": 200}
            self.assertTrue(await tool.confirm_mfa())
            event = signal.await_args.args[1]["event"]
            self.assertEqual(
                json.loads(signal.await_args.args[1]["data"]), {"approved": True}
            )
            signal.return_value = {
                "status": 200,
                "event": "wrong",
                "data": '{"approved":true}',
            }
            self.assertEqual((await run(tool, action="mfa_wait"))["status"], "error")
            signal.return_value = {
                "status": 200,
                "event": event,
                "data": '{"approved":true}',
            }
            r = await run(tool, action="mfa_wait", seconds=15)
            self.assertTrue(r["operator_confirmed"])
            self.assertNotIn(event, str(r))
            self.assertFalse(await tool.confirm_mfa())
            await run(tool, action="close")

    async def test_host_cdp_and_event_privacy(self):
        cdp = Mock(send=AsyncMock(return_value={}))
        page = Mock()
        page.context.new_cdp_session = AsyncMock(return_value=cdp)
        browser = Browser("fake")
        browser.page = page
        self.assertIs(await browser.cdp_session(), cdp)
        self.assertIs(await browser.cdp_session(), cdp)
        self.assertEqual(cdp.on.call_count, 3)
        for listener in cdp.on.call_args_list:
            listener.args[1](
                {
                    "token": "secret",
                    "message": "secret",
                    "success": True,
                    "type": "turnstile",
                }
            )
        self.assertEqual(len(browser.captcha_events), 3)
        self.assertNotIn("secret", str(browser.captcha_events))
        result = await browser.act("cdp", "", "", "", "Runtime.evaluate", 0)
        self.assertEqual(result["status"], "error")
        cdp.send.assert_not_called()
        b = sc.browser_session(captcha_config={"apiKey": "secret", "autoSolve": False})
        self.assertNotIn("secret", str(b._get_declaration()))
        with self.assertRaises(ValueError):
            await b.get_cdp_session()
        with self.assertRaises(ValueError):
            sc.browser_session(captcha_config={"autoSolve": "yes"})

    def test_network_events_do_not_contain_credentials(self):
        inspector = browser_support.Diagnostics(Mock())
        for _ in range(100):
            inspector.network(
                NS(
                    url="https://example.com/private?secret=test",
                    resource_type="document",
                    method="GET",
                ),
                200,
            )
        self.assertEqual(len(inspector.events), 80)
        self.assertNotIn("private", str(inspector.events))
        self.assertNotIn("secret", str(inspector.events))

    async def test_trace_output(self):
        async def stop(*, path):
            with zipfile.ZipFile(path, "w") as z:
                z.writestr("trace.trace", "[]")

        ctx = NS(tracing=NS(stop=stop))
        r = await browser_support.save_trace(ctx)
        self.assertTrue(zipfile.is_zipfile(self.folder / r["artifact"]))
        self.assertEqual((self.folder / r["artifact"]).stat().st_mode & 0o077, 0)

    @patch("scrapeless.services.base.BaseService.request")
    @patch("scrapeless_google_adk.platform.requests.request")
    async def test_extensions_are_allowlisted(self, upload, request):
        path = self.folder / "approved.zip"
        with zipfile.ZipFile(path, "w") as z:
            z.writestr("manifest.json", "{}")
        t = sc.account_action(
            allowed=[
                "extension." + k for k in ("list", "get", "upload", "update", "delete")
            ],
            extension_files={"approved": path},
        )

        async def ext(op, **args):
            return await run(
                t, operation="extension." + op, parameters_json=json.dumps(args)
            )

        self.assertEqual(
            (await ext("upload", archive=str(path), name="x"))["status"], "error"
        )
        upload.assert_not_called()
        for op, method in [("upload", "POST"), ("update", "PUT")]:
            upload.return_value.status_code = 200
            upload.return_value.json.return_value = {"extensionId": "abc"}
            self.assertEqual(
                (await ext(op, archive="approved", id="abc", name="demo"))["status"],
                "success",
            )
            self.assertEqual(upload.call_args.args[0], method)
            self.assertFalse(upload.call_args.kwargs["allow_redirects"])
            self.assertEqual(
                upload.call_args.kwargs["files"]["file"][0], "approved.zip"
            )
        for op, resp in (
            ("list", []),
            ("get", {"extensionId": "abc"}),
            ("delete", {"success": True}),
        ):
            request.return_value = {"status": 200, "data": resp}
            self.assertEqual((await ext(op, id="abc"))["status"], "success")
        self.assertEqual((await ext("delete", id="../other"))["status"], "error")
