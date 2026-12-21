import ipaddress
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

import requests

import scrapeless_google_adk as sc
from scrapeless_google_adk import browser_support, platform
from scrapeless_google_adk.browser import Browser


async def run(tool, **args):
    return await tool.run_async(args=args, tool_context=None)


class BrowserProxyTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.folder = Path(self.enterContext(TemporaryDirectory()))
        self.enterContext(
            patch.dict(
                os.environ,
                {
                    "SCRAPELESS_API_KEY": "private-key",
                    "SCRAPELESS_PROXY_REGION": "ap",
                    "SCRAPELESS_ARTIFACT_DIR": str(self.folder),
                },
                clear=True,
            )
        )

    def test_host_channel_isolation(self):
        for k in ("residential", "datacenter", "ipv6"):
            url = urlsplit(
                platform.proxy_url(k, country="US", minutes=7, session_id="fixed")
            )
            self.assertEqual(url.hostname, "gw-ap.scrapeless.io")
            self.assertEqual(url.username, f"CHANNEL-proxy.{k}-country_US-r_7m-s_fixed")
        with self.assertRaises(ValueError):
            platform.proxy_url("isp")
        os.environ["SCRAPELESS_PROXY_DATACENTER_GATEWAY"] = "example.com:3128"
        with self.assertRaises(ValueError):
            platform.proxy_url("datacenter")
        os.environ["SCRAPELESS_PROXY_REGION"] = "example.com"
        with self.assertRaises(ValueError):
            platform.proxy_url("ipv6")

    @patch("scrapeless_google_adk.platform.requests.Session")
    async def test_probe_requires_real_ipv6_and_masks_failures(self, session):
        http = session.return_value.__enter__.return_value
        r = http.get.return_value
        r.status_code = 200
        tool = sc.proxy_config()
        result = await run(tool, kind="ipv6")
        http.get.assert_not_called()
        self.assertFalse(result["network_tested"])
        for value in ("127.0.0.1", "8.8.8.8", "::ffff:8.8.8.8", "not-an-ip", "::1"):
            r.json.return_value = {"ip": value}
            self.assertEqual(
                (await run(tool, kind="ipv6", verify=True))["status"], "error"
            )
        r.json.return_value = {"ip": "2606:4700:4700::1111"}
        result = await run(tool, kind="ipv6", verify=True)
        self.assertEqual(result["ip_version"], 6)
        self.assertTrue(result["network_tested"])
        self.assertFalse(http.trust_env)
        self.assertFalse(http.get.call_args.kwargs["allow_redirects"])
        self.assertIn("https", http.get.call_args.kwargs["proxies"])
        self.assertNotIn("2606", str(result))
        http.get.side_effect = requests.exceptions.ProxyError("private-key")
        result = await run(tool, kind="residential", verify=True)
        self.assertEqual(result["status"], "error")
        self.assertNotIn("private-key", str(result))

    def mock_browser(self):
        pw = self.enterContext(patch("playwright.async_api.async_playwright"))
        driver = Mock(stop=AsyncMock())
        pw.return_value.start = AsyncMock(return_value=driver)
        probe = Mock(close=AsyncMock(), url=platform.exit_endpoint("datacenter"))
        probe.goto = AsyncMock(
            return_value=NS(
                url=probe.url + "&source=test",
                status=200,
                request=NS(redirected_from=None),
            )
        )
        probe.locator.return_value.inner_text = AsyncMock(
            return_value='{"ip":"8.8.8.8"}'
        )
        page = Mock()
        ctx = Mock(new_page=AsyncMock(side_effect=[probe, page]))
        connection = Mock(contexts=[ctx], close=AsyncMock())
        driver.chromium.connect_over_cdp = AsyncMock(return_value=connection)
        self.enterContext(
            patch(
                "scrapeless_google_adk.browser.proxy_exit",
                return_value=ipaddress.ip_address("8.8.8.8"),
            )
        )
        return driver, probe, connection, ctx

    @unittest.skipUnless(find_spec("playwright"), "optional browser extra")
    async def test_browser_v2_options_and_same_exit(self):
        driver, probe, connection, _ = self.mock_browser()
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
            proxy_type="datacenter",
        )
        self.assertTrue(result["exit_verified"])
        options = parse_qs(
            urlsplit(driver.chromium.connect_over_cdp.await_args.args[0]).query
        )
        self.assertIn("proxyURL", options)
        self.assertNotIn("proxyUrl", options)
        self.assertNotIn("proxyCountry", options)
        self.assertEqual(options["extensionIds"], ["ext1,ext2"])
        self.assertEqual(options["sessionTTL"], ["240"])
        self.assertEqual(options["profilePersist"], ["true"])
        self.assertEqual(options["sessionRecording"], ["true"])
        self.assertEqual(json.loads(options["fingerprint"][0]), fp)
        self.assertNotIn("private-key", str(result))
        self.assertNotIn("8.8.8.8", str(result))
        probe.close.assert_awaited_once()
        await run(b, action="close")
        connection.close.assert_awaited_once()

    @unittest.skipUnless(find_spec("playwright"), "optional browser extra")
    async def test_no_navigation_after_different_exit(self):
        driver, probe, connection, ctx = self.mock_browser()
        probe.locator.return_value.inner_text.return_value = '{"ip":"1.1.1.1"}'
        b = sc.browser_session()
        r = await run(b, action="open", proxy_type="datacenter")
        self.assertEqual(r["status"], "error")
        self.assertEqual(ctx.new_page.await_count, 1)
        self.assertEqual(
            (await run(b, action="goto", url="https://example.org/"))["status"], "error"
        )
        probe.close.assert_awaited_once()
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
