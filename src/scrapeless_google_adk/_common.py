import asyncio
import ipaddress
import os
import re
from urllib.parse import urlsplit

from scrapeless import Scrapeless, ScrapelessError


def client(api_key: str | None) -> Scrapeless:
    key = (
        api_key or os.getenv("SCRAPELESS_API_KEY") or os.getenv("SCRAPELESS_KEY") or ""
    ).strip()
    if not key:
        raise ValueError(
            "Set SCRAPELESS_API_KEY or pass api_key to the tool constructor."
        )
    return Scrapeless({"api_key": key, "timeout": 45000})


def valid_id(value: str) -> bool:
    return isinstance(value, str) and bool(re.fullmatch(r"[a-zA-Z0-9_-]{1,256}", value))


def valid_url(url: str) -> bool:
    try:
        parts = urlsplit(url)
        host = (parts.hostname or "").rstrip(".")
        if (
            parts.scheme not in ("http", "https")
            or not host
            or parts.username is not None
            or parts.port == 0
            or "\\" in url
            or any(c.isspace() for c in url)
        ):
            return False
        try:
            return ipaddress.ip_address(host).is_global
        except ValueError:
            return (
                "." in host
                and not host.endswith((".local", ".localhost"))
                and not host.rsplit(".", 1)[1].isdigit()
            )
    except (TypeError, ValueError, AttributeError):
        return False


def error(message: str, task_id: str | None = None) -> dict:
    result = {"status": "error", "error": message}
    if task_id:
        result["task_id"] = task_id
    return result


async def query_task(fetch, task_id: str):
    """Retry a dropped status read once, without ever submitting a new task."""
    try:
        return await asyncio.to_thread(fetch, task_id)
    except ScrapelessError as exc:
        message = str(exc).lower()
        if not any(
            reason in message
            for reason in (
                "unexpected_eof",
                "connection reset",
                "connection aborted",
                "remote end closed",
                "read timed out",
            )
        ):
            raise
        await asyncio.sleep(2)
        return await asyncio.to_thread(fetch, task_id)


def request_error(exc: ScrapelessError, task_id: str | None = None) -> dict:
    # SDK exceptions can contain request details. Keep them out of model input.
    message = str(exc).lower()
    if re.search(r"(?:^|status |http )503\b", message):
        return error("Scrapeless service unavailable (HTTP 503).", task_id)
    if "timeout" in message or "timed out" in message:
        return error("Scrapeless request timed out.", task_id)
    if re.search(r"(?:^|status |http )40[13]\b", message) or "api key" in message:
        return error("Check the Scrapeless API key and product access.", task_id)
    if re.search(r"(?:^|status |http )400\b", message):
        return error(
            "Scrapeless returned HTTP 400. Check the input and task status.", task_id
        )
    return error(
        "Scrapeless request failed. Check access, quota and connectivity.", task_id
    )
