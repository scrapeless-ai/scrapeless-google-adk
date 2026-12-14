# Scrapeless tools for Google ADK

Use the Scrapeless Python SDK through native Google ADK function tools.
The base package includes web and shopping search, page retrieval, crawls
and ChatGPT tasks. It works with your existing ADK model.

## Try a search

In the environment where you installed the package, set
`SCRAPELESS_API_KEY` to a key with Google Search access.
Save the following as `search.py` and run `python search.py`.
This example can consume Scrapeless credits and requires no model key.

```python
import asyncio
from scrapeless_google_adk import web_search

tool = web_search()
data = asyncio.run(tool.run_async(
    args={"query": "IANA example domains", "limit": 3},
    tool_context=None,
))
print(data)
```

Check `status` and inspect `results` for relevant titles and links.
For a pending search, call `search_result()` with the returned task ID and
shopping flag. For an error, check product access and retain any task ID.

## Register tools

Pass `tools=[web_search(), shopping_search(), search_result()]` to an ADK agent
after importing those constructors from `scrapeless_google_adk`. The model provider
receives tool responses. Only request authorized public data.

The distribution includes the Python tools. The standalone examples are in
the source distribution under `examples/`.
