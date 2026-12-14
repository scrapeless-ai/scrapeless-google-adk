# Scrapeless for Google ADK

Add Google Search, Google Shopping, page retrieval, site crawls and AI Scraper
to a Python application as native Google ADK function tools. You can call a
tool directly or register it with an agent that uses your existing model.

## Install

Use Python 3.11 or later.

```bash
python -m pip install --upgrade scrapeless-google-adk
```

Get a key from the [Scrapeless dashboard](https://app.scrapeless.com/?utm_source=pypi&utm_medium=referral&utm_campaign=scrapeless-google-adk&utm_content=package-description).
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

## Comparison examples

The comparison scripts screen shopping titles before calculating the price
range. Review the `excluded` column in `listings.csv` for omitted rows. An
unknown edition still needs verification. The agent runner reports failed
or unfinished tool calls and accepts repeated `--require-tool` flags to
check for skipped steps.

Upgrading the wheel does not replace local examples. To get the scripts
from the latest release, use a fresh directory on macOS or Linux.

```bash
python -m pip download --no-deps --no-binary=scrapeless-google-adk scrapeless-google-adk
tar -xzf scrapeless_google_adk-*.tar.gz
cd scrapeless_google_adk-*/
python examples/run_agent.py --help
```
