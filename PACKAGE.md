# Scrapeless for Google ADK

Add Google Search, Google Shopping, page retrieval, site crawls and AI Scraper
to a Python application as native Google ADK function tools. You can call a
tool directly or register it with an agent that uses your existing model.

## Install

Use Python 3.11 or later.

```bash
python -m pip install scrapeless-google-adk
```

Get a key from the [Scrapeless dashboard](https://app.scrapeless.com/).
Set it in the shell where you run Python.

```bash
export SCRAPELESS_API_KEY="YOUR_SCRAPELESS_API_KEY"
```

## Try a search without a model key

Save this as `search.py` and run `python search.py`. This example requires
Google Search access and may consume Scrapeless credits.

```python
import asyncio
from scrapeless_google_adk import web_search

tool = web_search()
data = asyncio.run(tool.run_async(
    args={"query": "IANA example domains", "limit": 3},
    tool_context=None,
))

if data["status"] == "success":
    print("Results found", len(data["results"]))
    for row in data["results"]:
        print(row["title"], row.get("link", ""))
else:
    print(data)
```

If the status is `pending`, call `search_result().run_async` with
`args={"task_id": data["task_id"], "shopping": data["shopping"]}` and
`tool_context=None` to check the same task. For an error, check product
access and keep any returned task ID.

## Register tools with an agent

```python
from google.adk.agents import Agent
from scrapeless_google_adk import search_result, shopping_search, web_search

root_agent = Agent(
    name="research_agent",
    model="gemini-flash-latest",
    instruction="Search for the requested information and cite returned links.",
    tools=[web_search(), shopping_search(), search_result()],
)
```

The example uses Gemini. Configure your own ADK-supported model and its
credentials before running the agent. Your provider receives tool results
and may charge for model use. Only request authorized public data.

The wheel includes the Python tools. For runnable scripts such as
`examples/compare.py`, download and unpack the source archive from the
[PyPI release files](https://pypi.org/project/scrapeless-google-adk/#files).
