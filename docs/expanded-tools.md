# Expanded tools for Google ADK

Install the checkout with `python -m pip install -e '.[models,browser,webhooks]'`.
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
| `google_trends` | Set `data_type` to `interest_over_time`, `interest_by_subregion`, `compared_breakdown_by_region`, `related_queries`, `autocomplete` or `trending_now`. For comparison, use a comma-separated query. For current trends, supply `geo` and `hours`. The service rejected `related_topics` during testing. |
| `google_vertical` | Supply a query and choose `images`, `local`, `videos`, `web`, `jobs`, `news` or `short_videos` for `mode`. Use `google_search` for ordinary organic results and `shopping_search` for listings. |
| `amazon_scrape` | For `product` or `seller`, supply `url`. For `keywords` or `rufus`, supply `keywords` and an optional marketplace suffix in `domain`. |
| `tiktok_scrape` | Use `user_detail` with a username, `user_work` with a public `sec_uid`, or `shop_page` with a product ID and matching `region`. Pass the value in `identifier`. |

All four tools above use `source_result` for pending requests. Ordinary and shopping searches use `search_result`.

## Pages and crawls

Use authorized public URLs. The built-in agent checks URLs against the current user message.
Applications accepting untrusted users should also enforce their own destination and redirect policies.

- `scrape_start` accepts one to ten entries in `urls`. Resume with `scrape_result` using the returned `task_id` and `batch` flag.
- `crawl_start` accepts a starting URL, a limit of one to ten pages, `max_depth`, `include_paths` and `exclude_paths`. Poll `crawl_result`. The runner only accepts a cancellation command of the form `crawl_cancel TASK_ID`.
- Both paths support `formats` such as `markdown`, `html`, `rawHtml`, `links`, `screenshot` and `screenshot@fullPage`. Optional settings include `only_main_content`, `wait_ms` and `browser_country`.
- For Web Unlocker, choose `scrape_markdown`, `scrape_html` or `scrape_screenshot`. Text tools accept `js_render`, `country`, `redirect` and non-sensitive `headers_json`. The agent allows GET. Direct callers can select POST.
- `google_page` reads a supplied Google Maps, Hotels, Flights or Scholar URL through Web Unlocker. It returns page text where available. Only Hotels returned usable text in testing. It provides no structured maps, hotel, fare or paper data.

## AI Scraper and notifications

Pass a public `prompt` and an `engine` to `ai_scraper_start`. Choose `chatgpt` (default),
`perplexity`, `gemini`, `copilot`, `google_ai_mode`, `google_ai_overview`, `grok`,
`alexa`, `bing_ai_mode` or `meta_ai`. Your ADK model is configured separately.

Specify a two-letter `country`. ChatGPT and Perplexity support `web_search`.
ChatGPT, Gemini and both Google engines accept `shopping`. Both Google engines
also accept `location`. Copilot and Grok accept engine-specific `mode` values.
Call `ai_scraper_result` for a pending task. Treat generated text as unverified.

To receive notifications, configure a trusted HTTPS endpoint with
`SCRAPELESS_WEBHOOK_URL` or pass `webhook_url` to the constructor.
In your receiving application, use
`scrapeless_google_adk.platform.verify_webhook(raw_body, headers, signing_secret)`
with the original request bytes. Reject verification errors and deduplicate
deliveries by message ID. The application hosts the endpoint and holds the secret.

## Browser and proxy

Install the browser extra. Call one `browser_session()` tool in sequence.
Start with `open`, then `goto` with a user-supplied URL. Use `text`, `html`,
`snapshot`, `screenshot`, `scroll`, `wait`, `wait_for`, `back` or `forward`.
Always call `close` in a cleanup block. Use one tool instance per direct caller
when passing `tool_context=None`. ADK sessions use separate connections.

### Verify a proxy

Set the gateway, username and password from your dashboard as shown in
[.env.example](../.env.example). Export the settings in the host process.
For the official CLI channel format you may instead set
`SCRAPELESS_PROXY_REGION` to `ap`, `us` or `eu` and supply your Scrapeless API
key. This opt-in mode uses a US target and a ten-minute session by default.
Complete channel settings take priority. Partial settings fail validation.
Static ISP requires separately assigned credentials.

From the checkout, run the [proxy check](../examples/check_proxy.py). The first
command tests HTTPS through the selected channel. The second opens a real
browser. Both use traffic and the second also consumes browser time.

```bash
python examples/check_proxy.py residential
python examples/check_proxy.py datacenter --browser
```

- `proxy_config(kind, verify=True)` as tool arguments tests an HTTPS request through the selected proxy. The default `verify=False` only validates local settings. Check `status`, `network_tested` and `ip_version`.
- For the remote browser, pass `proxy_type` at `open`. Select `residential`, `datacenter`, `ipv6` or `isp`. The tool checks the host and browser against ipify using the same proxy credentials. It rejects redirects, non-public addresses, mismatched exits and IPv4 results for IPv6. It closes an unverified session before visiting the requested page. Never retry a failed proxy request without the proxy.
- Choose a sticky session. Rotating channels can change exits between checks. Verification applies at open. It cannot guarantee an unchanged address after rotation or expiry. Independent IP ownership classification is outside the check.
- The CLI-style IPv6 route did not return a verified IPv6 exit during testing. Static ISP needs an assigned resource. The browser service may require subscription access for custom proxies.
- For a residential channel, optional overrides include `country`, `state`, `city`, `minutes` and `session_id`. Keep credentials and connection URLs out of prompts. Use `platform.proxy_url` only in trusted application code.

### Session controls

| Feature | Setup and behavior |
| --- | --- |
| Duration | Set `ttl` in seconds at open. This integration accepts 60 to 900 and defaults to 180. |
| Interaction | Enable `SCRAPELESS_BROWSER_INTERACTIONS=1` for click, fill and press in the built-in agent. |
| Profiles | Set `SCRAPELESS_PROFILE_IDS` and choose `profile_id`. To save changes, allow `SCRAPELESS_PROFILE_PERSIST=1` and set `persist_profile=True`. |
| Browser settings | Define `SCRAPELESS_FINGERPRINTS` as a JSON object of named presets. Pass a preset name in `fingerprint`. The host controls platform, user agent, display size and locale. Arbitrary browser switches are excluded. |
| Extensions | List trusted installed IDs in `SCRAPELESS_EXTENSION_IDS` and pass an array in `extension_ids`. For upload or update, the host maps archive names to approved local ZIP files using `SCRAPELESS_EXTENSION_FILES`. Only enable specific account operations below. |
| Live view | Call `live`. Open the private text file under `SCRAPELESS_ARTIFACT_DIR` (default `outputs/artifacts`) while the session is active. |
| Recording | Enable `SCRAPELESS_RECORDING=1` and open with `record=True`. After close, look up `session_name` in Scrapeless session history for cloud replay. |
| Local playback | Enable `SCRAPELESS_LOCAL_TRACE=1` and request `local_trace=True` at open. Call `replay` to stop and save the trace, or collect the ZIP on close. Open it locally with `playwright show-trace outputs/artifacts/FILE.zip`. |
| Diagnostics | Call `devtools` for recent console levels, errors and network metadata. Pass `selector` to inspect tag, dimensions and visibility. Raw log text, request headers and bodies are excluded. |

Traces may contain sensitive information, including page data and network
requests. Use public test pages, protect artifacts and delete them when done.
The built-in agent reads the environment settings above. For direct Python
calls, pass `fingerprints`, `allowed_extensions`, `allow_local_trace` and
`allow_mfa` to the browser tool constructor as appropriate.

### Manual MFA

Enable `SCRAPELESS_MFA=1` for a trusted interactive host. Keep both recording
options off. Call `mfa` at the challenge to create a private live link. A human
completes the challenge on the original site. Never send a verification code to
the model. While waiting, the tool only permits `mfa_wait` and `close`.

In an interactive terminal the operator types `done` after completing the
challenge. In an embedded application, a trusted callback calls
`await tool.confirm_mfa(app_name, user_id, session_id)` for the same ADK session.
For a single direct caller using `tool_context=None`, call
`await tool.confirm_mfa()`. Only a confirmation flag is sent. Use `mfa_wait`
with `seconds=60` to receive it. Separately verify the expected page state.
An operator confirmation alone cannot establish that sign-in succeeded.

## Optional account operations

The built-in agent registers 21 tools by default. Enable the remaining tool with
`SCRAPELESS_ACCOUNT_ACTIONS=profile.list,session.list`, for example. An explicit
agent command can be `profile.list {"page_size": 5}`. Direct callers use
`sc.account_action(allowed=["profile.list"])` and pass `operation` and
`parameters_json` to the tool. Limit permissions and data visibility to trusted
callers. The agent forwards results to its model provider. Writes, removals,
queue pulls and actor commands can affect account state or spend credits.

Use the group and operation together, such as `dataset.items`. Lists support
`page` and `page_size` where applicable. Use `id` for the resource ID.

| Group | Operations and additional inputs |
| --- | --- |
| extension | `list`, `get` (id), `upload` (archive, name), `update` (id, archive, name), `delete` (id) |
| session | `list`, `live` (id) |
| profile | `list`, `get`, `create` (name), `delete` |
| actor | `run` (input, optional options), `runs`, `status` (run_id), `abort` (run_id), `build`, `build_status` and `abort_build` (build_id) |
| dataset | `list`, `create` (name), `get`, `rename` (name), `append` (items), `items`, `delete` |
| kv | `list`, `create` (name), `get`, `rename` (name), `delete`, `keys`, `read` (key), `write` (key, value), `remove` (key), `bulk_write` (items), `bulk_remove` (keys) |
| object | `list`, `create` (name), `get`, `delete`, `items`, `read` (object_id), `write` (name, text), `remove` (object_id) |
| queue | `list`, `get` (name, optional id), `create` (name, actor_id, run_id), `update` (name), `delete`, `push` (name, payload, deadline), `pull`, `ack` (message_id) |

Actor and storage list requests returned HTTP 503 during verification. Treat
those operations as experimental. Only enable them after confirming service
access in an isolated environment.
