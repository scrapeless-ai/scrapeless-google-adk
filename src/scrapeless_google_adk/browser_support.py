"""Host-side options and diagnostics for a single remote browser."""

import json
import os
import re
import tempfile
from collections import deque
from pathlib import Path
from urllib.parse import urlsplit
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

import requests

from ._common import valid_id
from .pages import save_capture


def fingerprint_option(preset):
    """Only standard display, locale and browser settings from the trusted host."""
    if (
        not isinstance(preset, dict)
        or not preset
        or set(preset) - {"userAgent", "platform", "screen", "localization"}
    ):
        raise ValueError
    if "platform" in preset and preset["platform"] not in ("Windows", "macOS", "Linux"):
        raise ValueError
    agent = preset.get("userAgent", "")
    if not isinstance(agent, str) or len(agent) > 512 or "\r" in agent or "\n" in agent:
        raise ValueError
    if "screen" in preset:
        screen = preset["screen"]
        if not isinstance(screen, dict) or set(screen) != {"width", "height"}:
            raise ValueError
        for field, minimum in (("width", 640), ("height", 480)):
            if type(screen[field]) is not int or not minimum <= screen[field] <= 16384:
                raise ValueError
    loc = preset.get("localization", {})
    if not isinstance(loc, dict) or set(loc) - {"timezone", "languages", "basedOnIp"}:
        raise ValueError
    if not isinstance(loc.get("basedOnIp", False), bool):
        raise TypeError("Expected a boolean for basedOnIp.")
    if "timezone" in loc:
        if not isinstance(loc["timezone"], str):
            raise ValueError
        try:
            ZoneInfo(loc["timezone"])
        except ZoneInfoNotFoundError as exc:
            raise ValueError from exc
    langs = loc.get("languages", ["en"])
    if (
        not isinstance(langs, list)
        or not 1 <= len(langs) <= 12
        or any(
            not isinstance(lang, str)
            or not re.fullmatch(r"[A-Za-z]{2,8}(?:-[a-zA-Z0-9]{1,8})*", lang)
            for lang in langs
        )
    ):
        raise ValueError
    return json.dumps(preset, separators=(",", ":"))


def live_view(token, session_name):
    # Bind by a unique random name. Never fall back to another running session.
    def get(path):
        r = requests.get(
            "https://api.scrapeless.com/browser/" + path,
            headers={"x-api-token": token},
            timeout=20,
            allow_redirects=False,
        )
        if r.status_code != 200:
            raise ValueError
        result = r.json()
        if result.get("code") != 200:
            raise ValueError
        return result["data"]

    matches = [
        item.get("taskId")
        for item in get("running")
        if (item.get("metadata") or {}).get("session_name") == session_name
    ]
    if len(matches) != 1 or not valid_id(matches[0]):
        raise ValueError
    link = get(matches[0] + "/live")
    if (
        not isinstance(link, str)
        or urlsplit(link).scheme != "https"
        or not urlsplit(link).hostname
    ):
        raise ValueError
    return save_capture(link.encode(), "txt")


class Diagnostics:
    """Bounded metadata only. No headers, query strings, page text or console arguments."""

    def __init__(self, page):
        self.events = deque(maxlen=80)
        page.on(
            "console",
            lambda msg: self.events.append(
                {
                    "type": "console",
                    "level": msg.type,
                    "line": msg.location.get("lineNumber"),
                }
            ),
        )
        page.on("pageerror", lambda _: self.events.append({"type": "pageerror"}))
        page.on("response", lambda r: self.network(r.request, r.status))
        page.on("requestfailed", lambda req: self.network(req, None))

    def network(self, req, status):
        self.events.append(
            {
                "type": "network",
                "resource": req.resource_type,
                "method": req.method,
                "host": urlsplit(req.url).hostname,
                "status": status,
            }
        )

    async def inspect(self, page, selector):
        if selector:
            return await page.locator(selector).first.evaluate("""el => {
              const style = getComputedStyle(el);
              const box = el.getBoundingClientRect();
              return {tag:el.tagName, width:box.width, height:box.height,
                      display:style.display, visibility:style.visibility};
            }""")
        return {"events": list(self.events)}


async def save_trace(context):
    folder = Path(os.getenv("SCRAPELESS_ARTIFACT_DIR", "outputs/artifacts"))
    folder.mkdir(parents=True, exist_ok=True, mode=0o700)
    with tempfile.NamedTemporaryFile(dir=folder, suffix=".zip", delete=False) as out:
        path = Path(out.name)
    try:
        await context.tracing.stop(path=path)
        if not path.stat().st_size:
            raise ValueError
        return {"artifact": path.name, "bytes": path.stat().st_size}
    except BaseException:
        path.unlink(missing_ok=True)
        raise
