"""One isolated Playwright connection per ADK session."""

import asyncio
from contextlib import suppress
from urllib.parse import urlencode, urlsplit

from google.adk.tools import FunctionTool, ToolContext

from ._common import client, error, valid_id, valid_url
from .pages import save_capture
from .platform import proxy_url


class Browser:
    def __init__(self, key):
        self.key = key
        self.driver = self.connection = self.page = None
        self.lock = asyncio.Lock()

    async def close(self):
        try:
            if self.connection:
                await self.connection.close()
        finally:
            if self.driver:
                await self.driver.stop()
            self.driver = self.connection = self.page = None

    async def connect(self, profile, record, proxy_type, country, proxy_options):
        from playwright.async_api import async_playwright

        options = {
            "token": self.key,
            "sessionTTL": 180,
            "sessionRecording": str(record).lower(),
        }
        if profile:
            options["profileId"] = profile
        if proxy_type:
            options["proxyUrl"] = proxy_url(
                proxy_type, country=country, **proxy_options
            )
        else:
            options["proxyCountry"] = country or "ANY"
        self.driver = await async_playwright().start()
        endpoint = "wss://browser.scrapeless.com/api/v2/browser?" + urlencode(options)
        self.connection = await self.driver.chromium.connect_over_cdp(
            endpoint, timeout=45000
        )
        context = self.connection.contexts[0]
        self.page = context.pages[0] if context.pages else await context.new_page()
        self.page.set_default_timeout(15000)

    async def act(self, action, url, selector, text, key, seconds):
        p = self.page
        if not p:
            return error("Open a browser first.")
        if action == "goto":
            if not valid_url(url):
                return error("A public URL is required.")
            response = await p.goto(url, wait_until="domcontentloaded", timeout=30000)
            if response and not response.ok:
                return error(f"Page returned HTTP {response.status}.")
        elif action == "back":
            await p.go_back(wait_until="domcontentloaded")
        elif action == "forward":
            await p.go_forward(wait_until="domcontentloaded")
        elif action == "click":
            await p.locator(selector).click()
        elif action == "fill":
            await p.locator(selector).fill(text)
        elif action == "press":
            await p.keyboard.press(key)
        elif action == "wait":
            await asyncio.sleep(seconds)
        elif action == "wait_for":
            await p.locator(selector).wait_for(state="visible")
        elif action == "scroll":
            if selector:
                await p.locator(selector).scroll_into_view_if_needed()
            else:
                await p.mouse.wheel(0, 900)
        elif action == "screenshot":
            return save_capture(await p.screenshot(type="png", full_page=True))
        elif action == "live":
            cdp = await p.context.new_cdp_session(p)
            try:
                info = await cdp.send("Agent.liveURL")
            finally:
                await cdp.detach()
            link = info.get("liveURL")
            if not link or urlsplit(link).scheme != "https":
                return error("Live view unavailable.")
            return save_capture(link.encode(), "txt")
        elif action in ("snapshot", "text", "html"):
            if action == "snapshot":
                value = await p.locator("body").aria_snapshot()
            elif action == "text":
                value = await p.locator(selector or "body").inner_text()
            else:
                value = await p.content()
            if not value.strip():
                return error("Page returned no content.")
            return {
                "status": "success",
                "data": value[:12000],
                "truncated": len(value) > 12000,
            }
        else:
            return error("Unsupported browser action.")
        return {"status": "success", "action": action, "title": await p.title()}


def browser_session(*, api_key=None):
    """Construct a tool for one application. Explicitly close every browser you open."""
    token = client(api_key).browser.api_key
    sessions = {}

    async def browser_session(
        action: str,
        tool_context: ToolContext,
        url: str = "",
        selector: str = "",
        text: str = "",
        key: str = "",
        seconds: int = 1,
        record: bool = False,
        profile_id: str = "",
        proxy_type: str = "",
        country: str = "",
        state: str = "",
        city: str = "",
        minutes: int = 0,
        session_id: str = "",
    ) -> dict:
        """Use open, goto, back, forward, click, fill, press, wait, wait_for, scroll, text, html, snapshot, screenshot, live or close. Use only public, authorized pages. Recording is opt-in at open. Close after use."""
        ctx = getattr(tool_context, "session", None)
        session = (ctx.app_name, ctx.user_id, ctx.id) if ctx else None
        if action in ("click", "fill", "wait_for") and not selector:
            return error("A selector is required.")
        if action == "press" and key not in (
            "Tab",
            "Enter",
            "ArrowDown",
            "ArrowUp",
            "Escape",
            "Space",
        ):
            return error("Unsupported key.")
        if (
            not 0 <= seconds <= 20
            or (profile_id and not valid_id(profile_id))
            or (country and not (country.isalpha() and len(country) == 2))
        ):
            return error("Invalid browser options.")
        if (state or city or minutes or session_id) and proxy_type != "residential":
            return error(
                "Select the residential channel for region or session overrides."
            )
        if action == "open" and session not in sessions:
            sessions[session] = Browser(token)
        browser = sessions.get(session)
        if not browser:
            return error("Open a browser first.")
        async with browser.lock:
            try:
                if action == "open":
                    if browser.page:
                        return error("Session already open.")
                    await browser.connect(
                        profile_id,
                        record,
                        proxy_type,
                        country.upper(),
                        {
                            "state": state,
                            "city": city,
                            "minutes": minutes,
                            "session_id": session_id,
                        },
                    )
                    return {"status": "success", "action": "open", "recording": record}
                if action == "close":
                    sessions.pop(session, None)
                    await browser.close()
                    return {"status": "success", "action": "close"}
                return await browser.act(action, url, selector, text, key, seconds)
            except ImportError:
                sessions.pop(session, None)
                return error("Install the browser extra for browser sessions.")
            except Exception:  # noqa: BLE001 - redact driver exceptions including session tokens
                # Playwright messages can contain the connection URL and token.
                if (
                    action == "open"
                    or not browser.connection
                    or not browser.connection.is_connected()
                ):
                    sessions.pop(session, None)
                    with suppress(Exception):
                        await browser.close()
                return error(
                    "Browser operation failed. Check the session, target and configuration."
                )

    async def close_session(app_name, user_id, session_id):
        browser = sessions.pop((app_name, user_id, session_id), None)
        if browser:
            async with browser.lock:
                await browser.close()

    tool = FunctionTool(browser_session)
    tool.close_session = close_session
    return tool
