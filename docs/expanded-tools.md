# Expanded tools for Google ADK

Run `python -m pip install --upgrade 'scrapeless-google-adk[models,webhooks]'` to include model adapters and webhook verification.
Set `SCRAPELESS_API_KEY` in the process that runs ADK. Direct tool calls use Scrapeless credits.
An agent also needs credentials for a model that supports tool calling.

## Check a trend without a model

```python
import asyncio
import scrapeless_google_adk as sc

async def check():
    response = await sc.google_trends().run_async(
        args={"query": "travel backpack", "geo": "US", "limit": 12},
        tool_context=None,
    )
    lookup = sc.source_result()
    for _ in range(12):
        if response["status"] != "pending":
            break
        await asyncio.sleep(5)
        response = await lookup.run_async(
            args={"task_id": response["task_id"], "limit": response["limit"]},
            tool_context=None,
        )
    print(response)

asyncio.run(check())
```

Inspect `data.interest_over_time` and `truncated`. A sample limited to 12 entries
may cover only part of the period. Keep the task ID if the last response is
pending. Starting another request can incur another charge.

| Tool | How to choose the request |
| --- | --- |
| `google_trends` | Set `data_type` to `interest_over_time`, `interest_by_subregion`, `compared_breakdown_by_region`, `related_queries`, `autocomplete` or `trending_now`. For comparison, use a comma-separated query. For current trends, supply `geo` and `hours`. |
| `google_vertical` | Supply a query and choose `images`, `local`, `videos`, `web`, `jobs`, `news` or `short_videos` for `mode`. Use `google_search` for ordinary organic results and `shopping_search` for listings. |
| `amazon_scrape` | For `product` or `seller`, supply `url`. For `keywords` or `rufus`, supply `keywords` and an optional marketplace suffix in `domain`. |
| `tiktok_scrape` | For a public profile, set `operation` to `user_detail` and pass the username in `identifier`. For a video list, use `user_work` and pass the public `sec_uid` in `identifier`. |

Google Search, Shopping and vertical searches accept `tbs` (for example, `qdr:w` for a week) and either a plain `location` or an encoded `uule`. For Amazon keyword search, set `department` to the marketplace alias. For TikTok `user_work`, supply the cursor as a string and `count` as a positive integer. The default initial cursor is `"0"`. A response may omit the next cursor. Keep post IDs to remove duplicates. The separate `limit` caps returned lists locally.

All four tools above use `source_result` for pending requests. Ordinary and shopping searches use `search_result`.

## Pages and crawls

Use authorized public URLs. The built-in agent checks URLs against the current user message.
Applications accepting untrusted users should also enforce their own destination and redirect policies.

- `scrape_start` accepts one to ten entries in `urls`. Resume with `scrape_result` using the returned `task_id` and `batch` flag.
- Inspect `pages` before using a result. A completed job can return zero pages. For an empty batch or site crawl, the tool checks the job's error report and returns a short reason when available. A batch with fewer usable pages than the reported total includes `partial=True`. The example runner requires a usable page for each distinct input URL. Check for redirects when several URLs lead to the same page.
- If a batch fails, try a single URL with `scrape_start`. For a standalone screenshot, use `scrape_screenshot` from Web Unlocker. These are separate requests that may incur charges. The tools do not automatically resubmit jobs.
- `crawl_start` accepts a starting URL, a limit of one to ten pages, `max_depth`, `include_paths` and `exclude_paths`. Poll `crawl_result`. In the built-in agent, use `crawl_start URL` or `crawl_start URL limit=2` to authorize discovery. Single-page requests cannot start a site crawl. The runner only accepts a cancellation command of the form `crawl_cancel TASK_ID`.
- Both paths support `formats` such as `markdown`, `html`, `rawHtml`, `links`, `screenshot` and `screenshot@fullPage`. Use `only_main_content`, `wait_ms`, `timeout_ms`, `include_tags`, `exclude_tags`, public `headers_json` and `browser_country` to control retrieval. A nonzero page timeout must exceed the wait. Use `session_name`, `session_ttl` (60 to 900 seconds) and `session_recording` for browser sessions. Recording requires host permission in the built-in agent.
- A site crawl also accepts `max_discovery_depth`, `allow_backward_links`, `ignore_sitemap`, `deduplicate_similar_urls`, `ignore_query_parameters`, `regex_on_full_url` and `delay`. The agent needs `SCRAPELESS_EXTERNAL_LINKS=1` in the host and `allow_external_links=True` on the call to follow external links. Limit crawls to authorized destinations. Inspect the returned pages even when a task reports completion.
- For Web Unlocker, choose `scrape_markdown`, `scrape_html`, `scrape_plaintext` or `scrape_screenshot`. HTML and Markdown accept `js_render`. Text tools accept `country`, `redirect` and non-sensitive `headers_json`. The agent allows GET. Direct callers can select POST.
- `google_page` reads a supplied Google Maps, Hotels, Flights or Scholar URL through Web Unlocker. It returns page text where available. Verify the requested content before relying on the result. It provides no structured maps, hotel, fare or paper data.

### Extract a rendered element

Pass `selector` and `instructions_json` to any of the four Web Unlocker tools. These options enable rendering. The screenshot tool supports `image_format="png"` or `"jpeg"`. A selector takes precedence over a full-page screenshot.

```python
import asyncio
from scrapeless_google_adk import scrape_plaintext

result = asyncio.run(scrape_plaintext().run_async(
    args={
        "url": "https://www.iana.org/help/example-domains",
        "selector": "h1",
        "instructions_json": '[{"waitFor":["h1",5000]}]',
    },
    tool_context=None,
))
print(result)
```

The built-in agent supports `wait` and `waitFor` by default. Enable `SCRAPELESS_BROWSER_INTERACTIONS=1` for `click`, `fill`, `keyboard` and host-approved `evaluate` scripts. Configure trusted aliases with `scripts={"heading": "document.title"}` in Python or `SCRAPELESS_RENDER_SCRIPTS` as a JSON object in the host. Use `[{"evaluate":"heading"}]` as the instruction array. Never include credentials in instructions.

## AI Scraper and notifications

Pass a public `prompt` and an `engine` to `ai_scraper_start`. Choose `chatgpt` (default),
`perplexity`, `gemini`, `copilot`, `google_ai_mode`, `google_ai_overview`, `grok`,
`alexa`, `bing_ai_mode` or `meta_ai`. Your ADK model is configured separately.

Specify a two-letter `country`. ChatGPT and Perplexity support `web_search`.
ChatGPT, Gemini and both Google engines accept `shopping`. Both Google engines
also accept `location`. Copilot and Grok accept engine-specific `mode` values.
Call `ai_scraper_result` for a pending task. Treat generated text as unverified.

Set `save_raw=True` on both AI tool constructors or enable `SCRAPELESS_SAVE_AI_RAW=1` in the host. The model receives a bounded answer and the filename in `raw_artifact`. The full terminal JSON response stays in `SCRAPELESS_ARTIFACT_DIR` (default `outputs/artifacts`). Protect files containing prompts or third-party data. Check `raw_save_error` if no file was written.

To receive notifications, configure a trusted HTTPS endpoint with
`SCRAPELESS_WEBHOOK_URL` or pass `webhook_url` to the constructor.
In your receiving application, use
`scrapeless_google_adk.platform.verify_webhook(raw_body, headers, signing_secret)`
with the original request bytes. Reject verification errors and deduplicate
deliveries by message ID. The application hosts the endpoint and holds the secret.
