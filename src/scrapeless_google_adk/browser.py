"""One isolated Playwright connection per ADK session."""

import asyncio
import json
import secrets
from contextlib import suppress
from urllib.parse import urlencode, urlsplit

from google.adk.tools import FunctionTool, ToolContext

from ._common import client, error, valid_id, valid_url
from .browser_support import Diagnostics, fingerprint_option, live_view, save_trace
from .pages import save_capture
from .platform import exit_endpoint, parse_exit, proxy_exit, proxy_url


def _probe_destination(url, kind):
    parsed = urlsplit(url)
    return (
        parsed.scheme == "https"
        and parsed.hostname == urlsplit(exit_endpoint(kind)).hostname
        and parsed.port in (None, 443)
        and parsed.username is None
        and parsed.path in ("", "/")
    )


class Browser:
    def __init__(self, key):
        self.key = key
        self.driver = self.connection = self.page = None
        self.lock = asyncio.Lock()
        self.name = "adk-" + secrets.token_hex(10)
        self.challenge = None
        self.cdp = None
        self.record = False
        self.tracing = False
        self.trace = {}
        self.route = {}
        self.diagnostics = None

    async def finish_trace(self):
        if self.tracing:
            self.trace = await save_trace(self.page.context)
            self.tracing = False
        return self.trace

    async def close(self):
        try:
            if self.connection:
                try:
                    if self.cdp is not None:
                        with suppress(Exception):
                            await self.cdp.detach()
                    await self.finish_trace()
                finally:
                    await self.connection.close()
        finally:
            try:
                if self.driver:
                    await self.driver.stop()
            finally:
                self.driver = self.connection = self.page = None
                self.challenge = None

    async def connect(
        self,
        profile,
        record,
        proxy_type,
        country,
        proxy_options,
        *,
        ttl=180,
        extensions=(),
        fingerprint="",
        local_trace=False,
        persist=False,
    ):
        from playwright.async_api import async_playwright

        self.record = record
        options = {
            "token": self.key,
            "sessionTTL": ttl,
            "sessionName": self.name,
            "sessionRecording": str(record).lower(),
        }
        if profile:
            options["profileId"] = profile
            options["profilePersist"] = str(persist).lower()
        if extensions:
            options["extensionIds"] = ",".join(extensions)
        if fingerprint:
            options["fingerprint"] = fingerprint
        if proxy_type:
            address = proxy_url(
                proxy_type, country=country, api_key=self.key, **proxy_options
            )
            # The remote v2 endpoint treats the URL acronym as case sensitive.
            options["proxyURL"] = address
            expected = await asyncio.to_thread(proxy_exit, proxy_type, address)
        else:
            options["proxyCountry"] = country or "ANY"
        self.driver = await async_playwright().start()
        endpoint = "wss://browser.scrapeless.com/api/v2/browser?" + urlencode(options)
        self.connection = await self.driver.chromium.connect_over_cdp(
            endpoint, timeout=45000
        )
        context = self.connection.contexts[0]
        if proxy_type:
            probe = await context.new_page()
            try:
                r = await probe.goto(
                    exit_endpoint(proxy_type),
                    wait_until="domcontentloaded",
                    timeout=25000,
                )
                if (
                    not r
                    or r.status != 200
                    or not _probe_destination(r.url, proxy_type)
                    or not _probe_destination(probe.url, proxy_type)
                    or r.request.redirected_from
                ):
                    raise ValueError
                actual = parse_exit(
                    proxy_type, json.loads(await probe.locator("body").inner_text())
                )
                if actual != expected:
                    raise ValueError
                self.route = {
                    "proxy_type": proxy_type,
                    "exit_verified": True,
                    "ip_version": actual.version,
                }
            finally:
                await probe.close()
        self.page = await context.new_page()
        self.page.set_default_timeout(15000)
        self.diagnostics = Diagnostics(self.page)
        if local_trace:
            await context.tracing.start(screenshots=True, snapshots=True, sources=False)
            self.tracing = True

    async def signal(self, command, params, timeout):
        if self.cdp is None:
            self.cdp = await self.page.context.new_cdp_session(self.page)
        return await asyncio.wait_for(self.cdp.send(command, params), timeout)

    async def approve(self):
        if not self.challenge:
            return False
        result = await self.signal(
            "Signal.send",
            {"event": self.challenge, "data": json.dumps({"approved": True})},
            10,
        )
        return result.get("status") == 200

    async def wait_confirmation(self, timeout):
        if not self.challenge:
            return error("Start a manual MFA handoff first.")
        event = self.challenge
        result = await self.signal(
            "Signal.wait", {"event": event, "timeout": timeout * 1000}, timeout + 5
        )
        if result.get("status") != 200 or result.get("event") != event:
            return error("Manual confirmation was not received.")
        data = result.get("data")
        if isinstance(data, str):
            data = json.loads(data)
        if not isinstance(data, dict) or data.get("approved") is not True:
            return error("Invalid confirmation.")
        self.challenge = None
        return {"status": "success", "action": "mfa_wait", "operator_confirmed": True}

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
        elif action in ("live", "mfa"):
            if action == "mfa" and (self.record or self.tracing or self.trace):
                return error(
                    "Use a session without recording for manual authentication."
                )
            info = await asyncio.to_thread(live_view, self.key, self.name)
            if action == "mfa":
                self.challenge = "adk_" + secrets.token_hex(10)
            return {**info, "action": action, "awaiting_operator": action == "mfa"}
        elif action == "mfa_wait":
            return await self.wait_confirmation(seconds)
        elif action == "devtools":
            return {
                "status": "success",
                "action": action,
                "data": await self.diagnostics.inspect(p, selector),
            }
        elif action == "replay":
            if not self.record and not self.tracing and not self.trace:
                return error(
                    "Enable recording or local_trace when opening the session."
                )
            return {
                "status": "success",
                "action": action,
                "session_name": self.name,
                "history_after_close": self.record,
                **await self.finish_trace(),
            }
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


def browser_session(
    *,
    api_key=None,
    fingerprints=None,
    allowed_extensions=(),
    allow_mfa=False,
    allow_local_trace=False,
):
    """Construct a tool for one application. Explicitly close every browser you open."""
    token = client(api_key).browser.api_key
    sessions = {}
    presets = {
        name: fingerprint_option(fp) for name, fp in (fingerprints or {}).items()
    }
    allowed = frozenset(allowed_extensions)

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
        ttl: int = 180,
        extension_ids: list[str] | None = None,
        fingerprint: str = "",
        local_trace: bool = False,
        persist_profile: bool = False,
    ) -> dict:
        """Use open (ttl in seconds, allowed extension_ids, fingerprint preset, record, local_trace or proxy_type), goto, back, forward, click, fill, press, wait, wait_for, scroll, text, html, snapshot, screenshot, live, replay, devtools (optional selector), mfa, mfa_wait or close. Never pass authentication codes. Close after use."""
        ctx = getattr(tool_context, "session", None)
        session = (ctx.app_name, ctx.user_id, ctx.id) if ctx else None
        extensions = extension_ids or []
        if action != "open" and (
            profile_id
            or record
            or proxy_type
            or country
            or state
            or city
            or minutes
            or session_id
            or extensions
            or fingerprint
            or local_trace
            or persist_profile
            or ttl != 180
        ):
            return error("Session options only apply to open.")
        if (
            type(ttl) is not int
            or not 60 <= ttl <= 900
            or (persist_profile and not profile_id)
        ):
            return error(
                "Use a TTL of 60-900 seconds and provide a profile before saving it."
            )
        if not isinstance(extensions, list) or any(
            not valid_id(e) or e not in allowed for e in extensions
        ):
            return error("Use host-approved extension IDs.")
        if fingerprint and fingerprint not in presets:
            return error("Use a configured fingerprint preset.")
        if local_trace and not allow_local_trace:
            return error("Enable local traces in the host first.")
        if action in ("mfa", "mfa_wait") and not allow_mfa:
            return error("Manual MFA is disabled in this host.")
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
            type(seconds) is not int
            or not 0 <= seconds <= (180 if action == "mfa_wait" else 20)
            or (action == "mfa_wait" and seconds == 0)
            or (profile_id and not valid_id(profile_id))
            or (country and not (country.isalpha() and len(country) == 2))
        ):
            return error("Invalid browser options.")
        if (state or city or minutes or session_id) and not proxy_type:
            return error("Select a proxy channel for region or session overrides.")
        if action == "open" and session not in sessions:
            sessions[session] = Browser(token)
        browser = sessions.get(session)
        if not browser:
            return error("Open a browser first.")
        async with browser.lock:
            if sessions.get(session) is not browser:
                return error("The session closed before this action.")
            if browser.challenge and action not in ("mfa_wait", "close"):
                return error("Wait for the human operator before continuing.")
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
                        ttl=ttl,
                        extensions=extensions,
                        fingerprint=presets.get(fingerprint, ""),
                        local_trace=local_trace,
                        persist=persist_profile,
                    )
                    return {
                        "status": "success",
                        "action": "open",
                        "recording": record,
                        "session_name": browser.name,
                        "ttl": ttl,
                        **browser.route,
                    }
                if action == "close":
                    sessions.pop(session, None)
                    await browser.close()
                    return {
                        "status": "success",
                        "action": "close",
                        "session_name": browser.name,
                        "history_requested": browser.record,
                        **browser.trace,
                    }
                return await browser.act(action, url, selector, text, key, seconds)
            except asyncio.CancelledError:
                sessions.pop(session, None)
                with suppress(Exception):
                    await browser.close()
                raise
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
                if action == "open" and proxy_type:
                    return error(
                        "Could not verify the requested proxy route. Session closed."
                    )
                return error(
                    "Browser operation failed. Check the session, target and configuration."
                )

    async def close_session(app_name, user_id, session_id):
        browser = sessions.pop((app_name, user_id, session_id), None)
        if browser:
            async with browser.lock:
                await browser.close()

    async def confirm_mfa(app_name=None, user_id=None, session_id=None):
        """Trusted host callback. A human has finished the challenge in the live browser."""
        identity = (app_name, user_id, session_id) if session_id is not None else None
        browser = sessions.get(identity)
        if browser and allow_mfa:
            with suppress(Exception):
                return await browser.approve()
        return False

    tool = FunctionTool(browser_session)
    tool.confirm_mfa = confirm_mfa
    tool.close_session = close_session
    return tool
