"""Run an ADK turn. The default comparison requires usable shopping evidence."""

import argparse
import asyncio
from contextlib import aclosing
from datetime import UTC, datetime
from pathlib import Path

from google.adk.agents.run_config import RunConfig
from google.adk.runners import InMemoryRunner
from google.genai import types

from . import TOOL_NAMES as REGISTERED
from ._common import valid_id
from .listings import QUERY, export_search, http_link, save, write_report

RESULT_TOOL = {
    "scrape_start": "scrape_result",
    **{
        name: "source_result"
        for name in (
            "google_trends",
            "google_vertical",
            "amazon_scrape",
            "tiktok_scrape",
        )
    },
    "google_search": "search_result",
    "shopping_search": "search_result",
    "crawl_start": "crawl_result",
    "ai_scraper_start": "ai_scraper_result",
}
PAGE_FIELDS = {
    "google_page": "markdown",
    "scrape_markdown": "markdown",
    "scrape_html": "html",
}
TOOL_NAMES = REGISTERED

DEFAULT_PROMPT = (
    f"Use shopping_search once for '{QUERY}' in the US, in English, with limit 3. "
    "Compare the offers and identify possible size variants using title evidence. "
    "Omit all prices, even as plain numbers. The application displays them. "
    "Cite at least two priced listings by their original row numbers in separate "
    "brackets, like [S1] and [S2]. Do not print URLs or calculate totals. "
    "The application will attach the original links and calculate the range."
)


async def inspect_events(events, prompt, folder, *, required=()):
    comparison = prompt == DEFAULT_PROMPT
    calls = {}
    pending = {}
    completed = set()
    attempted = set()
    failures = []
    shopping = None
    answer = ""
    async for event in events:
        for call in event.get_function_calls():
            attempted.add(call.name)
            calls[(call.name, call.id)] = call.args or {}
            if call.name in (
                "account_action",
                "browser_session",
                "scrape_html",
                "scrape_markdown",
                "ai_scraper_start",
            ):
                print(f"Calling {call.name}", flush=True)
            else:
                print(f"Calling {call.name} with {call.args}", flush=True)
        for response in event.get_function_responses():
            data = response.response or {}
            name = response.name
            args = calls.pop((name, response.id), None)
            status = data.get("status")
            task_id = data.get("task_id")
            print(f"{name}: {status or 'unknown'}", flush=True)
            if data.get("error"):
                print(data["error"])
            if task_id and status != "success":
                print("Task ID:", task_id)
            if args is None:
                failures.append(f"{name}: unmatched response")
                continue
            # A result must match both the service and the exact outstanding ID.
            # Preserve the original search arguments for shopping validation.
            if name in RESULT_TOOL.values():
                original = (
                    pending.pop((name, task_id), None) if valid_id(task_id) else None
                )
                if (
                    not original
                    or args.get("task_id") != task_id
                    or (
                        name == "scrape_result"
                        and args.get("batch", False)
                        != (len(original[1].get("urls", [])) > 1)
                    )
                    or (
                        name == "search_result"
                        and args.get("shopping", False)
                        != (original[0] == "shopping_search")
                    )
                ):
                    failures.append(f"{name}: unmatched task")
                    continue
                name, args = original
            if (
                status == "pending"
                and not data.get("error")
                and valid_id(task_id)
                and name in RESULT_TOOL
            ):
                pending[(RESULT_TOOL[name], task_id)] = (name, args)
                continue
            if status != "success" or data.get("error"):
                failures.append(f"{response.name}: {status or 'invalid status'}")
                continue

            if name in PAGE_FIELDS:
                body = data.get(PAGE_FIELDS[name])
                usable = (
                    isinstance(body, str)
                    and body.strip()
                    and http_link(data.get("url"))
                    and data["url"] == args.get("url")
                )
            elif name == "scrape_screenshot":
                usable = (
                    data.get("url") == args.get("url")
                    and data.get("artifact")
                    and data.get("bytes", 0) > 0
                )
            elif name == "browser_session":
                usable = (
                    (args.get("action") and data.get("action") == args.get("action"))
                    or data.get("data")
                    or data.get("artifact")
                )
                if args.get("action") == "open" and args.get("proxy_type"):
                    usable = (
                        usable
                        and data.get("exit_verified") is True
                        and data.get("proxy_type") == args["proxy_type"]
                    )
                if args.get("action") == "mfa_wait":
                    usable = usable and data.get("operator_confirmed") is True
            elif name == "crawl_cancel":
                usable = data.get("cancelled") and task_id == args.get("task_id")
            elif name == "proxy_config":
                usable = data.get("configured") is True and data.get(
                    "kind"
                ) == args.get("kind")
                if args.get("verify"):
                    usable = (
                        usable
                        and data.get("network_tested") is True
                        and data.get("ip_version") in (4, 6)
                    )
                    if args.get("kind") == "ipv6":
                        usable = usable and data.get("ip_version") == 6
            elif name == "account_action":
                usable = (
                    data.get("operation") == args.get("operation") and "data" in data
                )
            elif RESULT_TOOL.get(name) == "source_result":
                usable = bool(data.get("data"))
            elif name in ("crawl_start", "scrape_start"):
                usable = any(
                    http_link(page.get("url"))
                    and any(
                        (isinstance(page.get(k), str) and page[k].strip())
                        or (k == "links" and isinstance(page.get(k), list) and page[k])
                        for k in (args.get("formats") or ["markdown"])
                    )
                    for page in data.get("pages") or []
                    if isinstance(page, dict)
                )
            elif name == "ai_scraper_start":
                text = data.get("answer")
                usable = valid_id(task_id) and isinstance(text, str) and text.strip()
            elif name in ("shopping_search", "google_search"):
                rows = data.get("results") or []
                usable = any(
                    row.get("title") and http_link(row.get("link")) for row in rows
                )
                for row in rows:
                    if row.get("excluded"):
                        print(row["id"], "excluded:", row["excluded"])
                    else:
                        print(
                            "  ",
                            row.get("title"),
                            row.get("price", ""),
                            row.get("source", ""),
                        )
            else:
                usable = False
            if not usable:
                detail = "no usable evidence"
                if comparison and name == "shopping_search":
                    detail = "need two distinct listings with prices and links"
                failures.append(f"{name}: {detail}")
                continue
            completed.add(name)
            if name == "shopping_search" and (
                args.get("query", "").strip().casefold() == QUERY.casefold()
                and args.get("gl", "us").lower() == "us"
                and args.get("hl", "en").lower() == "en"
                and args.get("limit") == 3
            ):
                shopping = (args, data)
        if event.is_final_response() and event.content:
            answer = "".join(
                p.text or "" for p in event.content.parts or [] if not p.thought
            )
    failures.extend(f"{name}: missing response" for name, _ in calls)
    failures.extend(f"{name}: pending {job}" for (_, job), (name, _) in pending.items())
    failures.extend(f"{name}: not called" for name in sorted(set(required) - attempted))
    if failures:
        raise ValueError("Incomplete run: " + "; ".join(failures))
    if comparison:
        if shopping is None:
            raise ValueError(
                "Expected shopping_search for the requested US query and limit."
            )
        rows = export_search(folder, *shopping)
        save(folder / "analysis.json", {"answer": answer})
        write_report(folder, rows, answer)
    elif not completed or not answer.strip():
        raise ValueError("Expected usable tool results and a final answer.")
    print(answer)


async def main(prompt: str, folder: Path | None = None, *, required=()) -> None:
    from .research_agent import root_agent

    if set(required) - {tool.name for tool in root_agent.tools}:
        raise ValueError(
            "A required tool is disabled. Check configured account operations."
        )
    if prompt == DEFAULT_PROMPT:
        folder = folder or Path("outputs") / datetime.now(UTC).strftime(
            "agent-%Y%m%dT%H%M%S%fZ"
        )
        if folder.exists() and any(folder.iterdir()):
            raise ValueError("Choose a new output directory before starting the agent.")
    elif folder is not None:
        raise ValueError("--output-dir is only available for the default comparison.")
    async with InMemoryRunner(agent=root_agent, app_name="research_agent") as runner:
        session = await runner.session_service.create_session(
            app_name=runner.app_name, user_id="local"
        )
        message = types.Content(role="user", parts=[types.Part(text=prompt)])
        events = runner.run_async(
            user_id=session.user_id,
            session_id=session.id,
            new_message=message,
            # Allow one turn per requested tool plus a final answer.
            run_config=RunConfig(max_llm_calls=max(12, len(set(required)) + 1)),
        )
        try:
            async with aclosing(events):
                await inspect_events(events, prompt, folder, required=required)
        finally:
            for tool in root_agent.tools:
                if tool.name == "browser_session":
                    await tool.close_session(
                        session.app_name, session.user_id, session.id
                    )


def cli():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--output-dir", type=Path)
    parser.add_argument(
        "--require-tool",
        choices=TOOL_NAMES,
        action="append",
        default=[],
        help="Require successful evidence from this tool. Repeat for several tools.",
    )
    parser.add_argument("prompt", nargs="*")
    args = parser.parse_args()
    try:
        asyncio.run(
            main(
                " ".join(args.prompt) or DEFAULT_PROMPT,
                args.output_dir,
                required=args.require_tool,
            )
        )
    except (ValueError, FileExistsError) as exc:
        raise SystemExit(str(exc)) from None


if __name__ == "__main__":
    cli()
