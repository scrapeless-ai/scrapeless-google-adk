"""Run an ADK turn. The default comparison requires usable shopping evidence."""

import argparse
import asyncio
from contextlib import aclosing
from datetime import UTC, datetime
from pathlib import Path

from google.adk.agents.run_config import RunConfig
from google.adk.runners import InMemoryRunner
from google.genai import types
from listings import QUERY, export_search, http_link, save, write_report

DEFAULT_PROMPT = (
    f"Use shopping_search once for '{QUERY}' in the US, in English, with limit 3. "
    "Compare the titles, sellers and listed prices. Identify possible size variants. "
    "Cite at least two priced listings by their original row numbers in separate "
    "brackets, like [S1] and [S2]. Do not print URLs or calculate totals. "
    "The application will attach the original links and calculate the range."
)


async def inspect_events(events, prompt, folder):
    comparison = prompt == DEFAULT_PROMPT
    calls = {}
    pending = {}
    shopping = None
    usable = False
    answer = ""
    async for event in events:
        for call in event.get_function_calls():
            calls[(call.name, call.id)] = call.args or {}
            print(f"Calling {call.name} with {call.args}", flush=True)
        for response in event.get_function_responses():
            data = response.response or {}
            name = response.name
            args = calls.pop((name, response.id), None)
            print(f"{name}: {data.get('status', 'unknown')}", flush=True)
            if data.get("error"):
                print(data["error"])
            if data.get("task_id") and data.get("status") != "success":
                print("Task ID:", data["task_id"])
            if args is None:
                continue
            if name == "search_result" and args.get("shopping") is True:
                original = pending.get(args.get("task_id"))
                if original is None or data.get("task_id") != args.get("task_id"):
                    continue
                args = original
                name = "shopping_search"
            if name == "shopping_search" and data.get("status") == "pending":
                pending[data["task_id"]] = args
            if data.get("status") != "success":
                continue
            if name == "scrape_markdown":
                usable |= bool(data.get("markdown", "").strip()) and data.get(
                    "url"
                ) == args.get("url")
            rows = data.get("results") or []
            if name in ("google_search", "shopping_search", "search_result"):
                usable |= any(
                    row.get("title") and http_link(row.get("link")) for row in rows
                )
                for row in rows:
                    print(
                        "  ",
                        row.get("title"),
                        row.get("price", ""),
                        row.get("source", ""),
                    )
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
    if comparison:
        if shopping is None:
            raise ValueError(
                "Expected shopping_search for the requested US query and limit."
            )
        rows = export_search(folder, *shopping)
        save(folder / "analysis.json", {"answer": answer})
        write_report(folder, rows, answer)
    elif not usable or not answer.strip():
        raise ValueError("Expected usable tool results and a final answer.")
    print(answer)


async def main(prompt: str, folder: Path | None = None) -> None:
    from research_agent import root_agent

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
            run_config=RunConfig(max_llm_calls=5),
        )
        async with aclosing(events):
            await inspect_events(events, prompt, folder)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--output-dir", type=Path)
    parser.add_argument("prompt", nargs="*")
    args = parser.parse_args()
    try:
        asyncio.run(main(" ".join(args.prompt) or DEFAULT_PROMPT, args.output_dir))
    except (ValueError, FileExistsError) as exc:
        raise SystemExit(str(exc)) from None
