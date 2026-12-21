# Scrapeless for Google ADK

Add Google Search, Shopping, Trends, Amazon, TikTok, page retrieval and AI Scraper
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

## Register tools with your own agent

Choose the tools your application needs. This example adds three search tools.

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

## Compare Google Shopping listings

The latest version installs both commands. Run them in an empty working
directory. The fixed workflow searches for up to five US listings for
`travel backpack 30L`. It uses Google Search and AI Scraper with the same
Scrapeless key. Enable both products before running it.

```bash
python -m scrapeless_google_adk.compare search --output-dir outputs/guide
python -m scrapeless_google_adk.compare report --output-dir outputs/guide
```

Check the `excluded` column in `outputs/guide/listings.csv` and review
`outputs/guide/report.md`. The report requires at least two distinct
listings with USD prices and links. Check unverified capacities and
variants with sellers. If a task is pending, repeat the same command
with the same directory. For a new search, use a new directory.

## Run the built-in agent

The built-in agent registers 21 tools. It supports search, Trends, Amazon,
TikTok, single and batch retrieval, site crawls, screenshots, browser sessions,
proxy exit verification and ten AI Scraper engines. Install the browser
extra to open remote sessions. With a custom proxy, the tool compares the host and browser exits at startup. It closes the session if the check fails. Account operations require a separate, explicit
allowlist in the host application. Service availability varies by endpoint.
Google specialist URLs use best-effort page text. Google Trends related topics
may return an unsupported data type error.
Request only the services you need. Use public prompts and include the
exact authorized page or crawl URL in your message. Tool results go to
your model provider.

The following example uses the OpenAI API and Scrapeless Google Search.
Keep your Scrapeless key and set your own OpenAI key. Both services may
charge for usage.

```bash
python -m pip install --upgrade 'scrapeless-google-adk[models]'
export ADK_MODEL="openai/gpt-4.1-mini"
export OPENAI_API_KEY="YOUR_OPENAI_API_KEY"
python -m scrapeless_google_adk.run_agent --output-dir outputs/agent
```

Look for `shopping_search: success` and inspect `outputs/agent/report.md`.
Use a new directory on each run. If you omit `ADK_MODEL`, the agent uses
Gemini and requires `GOOGLE_API_KEY`.

To read one page instead, pass a question and require the HTML tool.

```bash
python -m scrapeless_google_adk.run_agent --require-tool scrape_html \
  "Read https://example.net/ as HTML and report the page title."
```

The command fails if a required tool is skipped or a result is unusable.
For pending tasks, the agent checks the original task ID. Save any ID
that remains pending and check it with the matching result tool before
submitting a new request.
