"""Validate an installed proxy channel without revealing its credentials or IP."""

import argparse
import asyncio
import json

from scrapeless_google_adk import browser_session, proxy_config
from scrapeless_google_adk.platform import exit_endpoint, parse_exit


async def check(kind, browser):
    if not browser:
        result = await proxy_config().run_async(
            args={"kind": kind, "verify": True}, tool_context=None
        )
        if result.get("status") != "success" or not result.get("network_tested"):
            raise SystemExit(result.get("error", "Channel was not verified."))
        print(f"{kind} HTTPS check passed (IPv{result['ip_version']}).")
        return

    tool = browser_session()

    async def call(action, **args):
        result = await tool.run_async(
            args={"action": action, **args}, tool_context=None
        )
        if result.get("status") != "success":
            raise SystemExit(result.get("error", "Browser action failed."))
        return result

    opened = await call("open", proxy_type=kind)
    try:
        if not opened.get("exit_verified") or opened.get("proxy_type") != kind:
            raise SystemExit("The requested browser route was not verified.")
        await call("goto", url=exit_endpoint(kind))
        page = await call("text")
        try:
            observed = parse_exit(kind, json.loads(page["data"]))
        except (KeyError, ValueError, TypeError):
            raise SystemExit(
                "The page did not return a valid public address."
            ) from None
        if observed.version != opened["ip_version"]:
            raise SystemExit("The address family changed after open.")
    finally:
        await call("close")
    print(
        f"{kind} browser route verified at open. Page check passed (IPv{observed.version})."
    )


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("kind", choices=["residential", "datacenter", "ipv6", "isp"])
    parser.add_argument(
        "--browser",
        action="store_true",
        help="Also compare the remote browser and host exits at open.",
    )
    args = parser.parse_args()
    asyncio.run(check(args.kind, args.browser))
