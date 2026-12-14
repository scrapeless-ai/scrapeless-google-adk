"""Run one Scrapeless search through an ADK FunctionTool without a model."""

import asyncio
import json

from scrapeless_google_adk import web_search


async def main() -> None:
    tool = web_search()
    args = {"query": "IANA example domains", "limit": 3}
    print(tool.name, args)
    result = await tool.run_async(args=args, tool_context=None)
    print(json.dumps(result, indent=2, ensure_ascii=False))
    if result["status"] != "success":
        raise SystemExit("Check the task state and keep any returned task_id.")
    if not result["results"]:
        print("The search returned no listings. Try a broader query.")


if __name__ == "__main__":
    asyncio.run(main())
