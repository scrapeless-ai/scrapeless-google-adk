import csv
import io
import sys
import unittest
from contextlib import redirect_stdout
from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace
from unittest.mock import AsyncMock, patch

from scrapeless_google_adk import compare, listings, run_agent

ROWS = [
    {
        "title": "Pack XS - XL",
        "price": "$85.00",
        "source": "Shop",
        "link": "https://example.com/one",
    },
    {
        "title": "Pack XXL - 4XL",
        "price": "$109",
        "source": "Shop",
        "link": "https://example.com/two",
    },
]
ARGS = {"query": listings.QUERY, "limit": 3}
SUCCESS = {"status": "success", "results": ROWS}


async def events(turns, answer):
    for name, args, result in turns:
        call = SimpleNamespace(name=name, args=args, id="call")
        reply = SimpleNamespace(name=name, response=result, id="call")
        yield SimpleNamespace(
            get_function_calls=lambda call=call: [call],
            get_function_responses=lambda reply=reply: [reply],
            is_final_response=lambda: True,
            content=SimpleNamespace(
                parts=[SimpleNamespace(text=answer, thought=False)]
            ),
        )


class ExampleTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.folder = Path(self.enterContext(TemporaryDirectory()))
        self.enterContext(redirect_stdout(io.StringIO()))

    async def agent(self, turns, note="[S1] and [S2]"):
        await run_agent.inspect_events(
            events(turns, note), run_agent.DEFAULT_PROMPT, self.folder
        )

    async def test_source_and_batch_result_matching(self):
        pending = {"status": "pending", "task_id": "id"}
        done = {"status": "success", "task_id": "id"}
        urls = ["https://example.com/", "https://example.org/"]
        turns = [
            ("google_trends", {"query": "tea"}, pending),
            (
                "source_result",
                {"task_id": "id"},
                {**done, "data": {"interest_over_time": [7]}},
            ),
            ("scrape_start", {"urls": urls}, {**pending, "batch": True}),
            (
                "scrape_result",
                {"task_id": "id", "batch": True},
                {**done, "pages": [{"url": url, "markdown": "ok"} for url in urls]},
            ),
        ]
        await run_agent.inspect_events(events(turns, "done"), "run", None)
        for missing in ([], [{"url": "https://example.net/", "markdown": "Other"}]):
            incomplete = turns.copy()
            pages = [{"url": urls[0], "markdown": "ok"}, *missing]
            incomplete[3] = ("scrape_result", turns[3][1], {**done, "pages": pages})
            with self.assertRaisesRegex(ValueError, "no usable evidence"):
                await run_agent.inspect_events(events(incomplete, "done"), "run", None)
        for index, args in (
            (1, {"task_id": "other"}),
            (3, {"task_id": "id", "batch": False}),
        ):
            invalid = turns.copy()
            invalid[index] = (turns[index][0], args, turns[index][2])
            with self.assertRaisesRegex(ValueError, "unmatched task"):
                await run_agent.inspect_events(events(invalid, "done"), "run", None)

    async def test_failed_page_must_not_be_masked_by_shopping(self):
        url = "https://example.org/"
        for response in (
            {"status": "error", "error": "Service error"},
            {"status": "success", "url": url, "markdown": " "},
            {"status": "success", "url": url + "other", "markdown": "Wrong page"},
        ):
            turns = [
                ("shopping_search", ARGS, SUCCESS),
                ("scrape_markdown", {"url": url}, response),
            ]
            for prompt in ("Compare and verify", run_agent.DEFAULT_PROMPT):
                with self.assertRaisesRegex(ValueError, "scrape_markdown"):
                    await run_agent.inspect_events(
                        events(turns, "Compare [S1] and [S2]"), prompt, self.folder
                    )
        self.assertFalse((self.folder / "report.md").exists())

    async def test_pending_or_omitted_task_is_not_success(self):
        turns = [("shopping_search", ARGS, SUCCESS)]
        with self.assertRaisesRegex(ValueError, "scrape_markdown"):
            await run_agent.inspect_events(
                events(turns, "done"), "custom", None, required={"scrape_markdown"}
            )
        turns.append(("google_search", ARGS, {"status": "pending", "task_id": "wait"}))
        with self.assertRaisesRegex(ValueError, "pending"):
            await run_agent.inspect_events(events(turns, "done"), "custom", None)
        turns.append(
            ("search_result", {"task_id": "wait"}, {**SUCCESS, "task_id": "wait"})
        )
        await run_agent.inspect_events(
            events(turns, "done"),
            "custom",
            None,
            required={"google_search", "shopping_search"},
        )

    def test_filter_keeps_audit_ids_and_rejects_bad_prices(self):
        raw = [
            {
                **ROWS[0],
                "title": "Values in Education and Education in Values",
                "price": "$80",
            },
            {
                **ROWS[0],
                "title": "Apple AirPods 4 with Active Noise Cancellation",
                "price": "$105",
            },
            {
                **ROWS[0],
                "title": "AirPods 4 Apple",
                "price": "$100.26",
                "snippet": "Noise Canceling",
            },
            {**ROWS[0], "title": "AirPods 4 case only", "price": "$8"},
            {**ROWS[0], "title": "AirPods 4 with accessories", "price": "$40"},
            {**ROWS[0], "title": "AirPods 3", "price": "$70"},
            {**ROWS[0], "title": "Apple Air Pod 4", "price": "$90"},
        ]
        args = {"query": "Apple AirPods 4"}
        rows = listings.export_search(
            self.folder, args, {"status": "success", "results": raw}
        )
        self.assertEqual([r["id"] for r in listings.comparable(rows)], ["S2", "S3"])
        self.assertEqual(rows[2]["variant"], "unspecified")
        self.assertEqual(rows[1]["variant"], "ANC in title")
        self.assertIn("Values in Education", (self.folder / "search.json").read_text())
        with self.assertRaises(ValueError):
            listings.validate_note("Compare [S1] vs [S2]", rows)
        listings.write_report(self.folder, rows, "Compare [S2] vs [S3]")
        report = (self.folder / "report.md").read_text()
        self.assertNotIn("$80", report)
        self.assertIn("$4.74", report)

    def test_model_never_receives_excluded_prices_even_on_resume(self):
        args = {"query": "Apple AirPods 4"}
        context = SimpleNamespace(state={})
        shopping = SimpleNamespace(name="shopping_search")
        raw = {
            "status": "success",
            "results": [
                {**ROWS[0], "title": "Off topic", "price": "$8"},
                {**ROWS[1], "title": "Apple AirPods 4", "snippet": "Noise canceling"},
            ],
        }
        first = listings.screen_shopping(shopping, args, context, raw)
        self.assertNotIn("$8", str(first))
        self.assertNotIn("Noise canceling", str(first))
        self.assertEqual(first["results"][1]["id"], "S2")
        listings.screen_shopping(
            shopping, args, context, {"status": "pending", "task_id": "job"}
        )
        resumed = listings.screen_shopping(
            SimpleNamespace(name="search_result"),
            {"shopping": True, "task_id": "job"},
            context,
            {**raw, "task_id": "job"},
        )
        self.assertEqual(resumed["results"], first["results"])
        self.assertIn("$8", str(raw))

    @patch.object(compare, "call")
    async def test_saved_search_is_screened_again_before_analysis(self, call):
        data = {
            "args": {"query": "Apple AirPods 4"},
            "response": {
                "results": [
                    {**ROWS[0], "title": "Other", "price": "$8"},
                    {**ROWS[0], "title": "AirPods 4 with ANC"},
                    {**ROWS[1], "title": "Apple AirPods 4"},
                ]
            },
        }
        listings.save(self.folder / "search.json", data)
        call.return_value = {"status": "success", "answer": "Compare [S2] vs [S3]"}
        with patch.object(
            sys, "argv", ["compare.py", "report", "--output-dir", str(self.folder)]
        ):
            await compare.main()
        self.assertNotIn('"$8"', call.await_args.kwargs["prompt"])
        self.assertNotIn("Other", (self.folder / "report.md").read_text())

    async def test_wrong_tool_or_wrong_query(self):
        for name, args in (
            ("google_search", ARGS),
            ("shopping_search", {**ARGS, "gl": "ca"}),
            ("shopping_search", {**ARGS, "query": "other"}),
        ):
            with self.assertRaises(ValueError):
                await self.agent([(name, args, SUCCESS)])
        self.assertFalse((self.folder / "report.md").exists())

    async def test_empty_shopping_rows(self):
        with self.assertRaisesRegex(ValueError, "two distinct"):
            await self.agent(
                [("shopping_search", ARGS, {"status": "success", "results": []})]
            )
        self.assertFalse((self.folder / "report.md").exists())

    async def test_matching_shopping_resume_and_export(self):
        first = ("shopping_search", ARGS, {"status": "pending", "task_id": "job"})
        second = (
            "search_result",
            {"shopping": True, "task_id": "job"},
            {**SUCCESS, "task_id": "job"},
        )
        await self.agent([first, second], r"Compare \[S1\] vs \[S2\]")
        with (self.folder / "listings.csv").open(encoding="utf-8-sig") as f:
            rows = list(csv.DictReader(f))
        self.assertEqual([r["candidate_group"] for r in rows], ["G1", "G1"])
        self.assertIn("$24.00", (self.folder / "report.md").read_text())
        with self.assertRaises(FileExistsError):
            await self.agent([first, second])

    async def test_unrelated_task_rejected(self):
        with self.assertRaises(ValueError):
            await self.agent(
                [
                    ("shopping_search", ARGS, {"status": "pending", "task_id": "job"}),
                    (
                        "search_result",
                        {"shopping": True, "task_id": "other"},
                        {**SUCCESS, "task_id": "other"},
                    ),
                ]
            )

    @patch.dict("os.environ", {"SCRAPELESS_API_KEY": "fixture"}, clear=True)
    async def test_original_tools_complete_in_one_turn(self):
        from scrapeless_google_adk.research_agent import root_agent

        names = [tool.name for tool in root_agent.tools]
        self.assertEqual(sorted(names), sorted(run_agent.TOOL_NAMES))
        self.assertEqual(len(names), len(set(names)))
        page = {"url": "https://example.org/"}
        job = {"task_id": "job"}
        pending = {**job, "status": "pending"}
        done = {**job, "status": "success"}
        turns = [
            ("google_search", ARGS, pending),
            ("shopping_search", ARGS, SUCCESS),
            ("scrape_markdown", page, {**page, "status": "success", "markdown": "Hi"}),
            ("scrape_html", page, {**page, "status": "success", "html": "<p>Hi</p>"}),
            ("crawl_start", page, pending),
            ("ai_scraper_start", {"prompt": "12 + 15"}, pending),
            ("crawl_result", job, pending),
            ("ai_scraper_result", job, {**done, "answer": "27"}),
            ("search_result", job, {**job, **SUCCESS}),
            ("crawl_result", job, {**done, "pages": [{**page, "markdown": "Hi"}]}),
        ]
        await run_agent.inspect_events(
            events(turns, "done"), "custom", None, required={t[0] for t in turns}
        )

    async def test_ai_immediate_answer_or_skipped_lookup(self):
        turns = [
            (
                "ai_scraper_start",
                {"prompt": "12 + 15"},
                {"status": "success", "task_id": "job", "answer": "27"},
            )
        ]
        await run_agent.inspect_events(events(turns, "27"), "custom", None)
        with self.assertRaisesRegex(ValueError, "ai_scraper_result: not called"):
            await run_agent.inspect_events(
                events(turns, "27"), "custom", None, required=["ai_scraper_result"]
            )

    async def test_job_must_match_service_id_and_result(self):
        page = {"url": "https://example.org/"}
        job = {"task_id": "job"}
        pending = {**job, "status": "pending"}
        done = {**job, "status": "success"}
        crawl = ("crawl_start", page, pending)
        ai = ("ai_scraper_start", {"prompt": "12 + 15"}, pending)
        cases = [
            [crawl, ("ai_scraper_result", job, {**done, "answer": "27"})],
            [ai, ("ai_scraper_result", {"task_id": "other"}, {**done, "answer": "27"})],
            [crawl, ("crawl_result", job, {**done, "pages": [{"markdown": "No URL"}]})],
            [
                crawl,
                ("crawl_result", job, {**done, "pages": [{**page, "markdown": " "}]}),
            ],
            [ai, ("ai_scraper_result", job, {**done, "answer": " "})],
            [ai, ("ai_scraper_result", job, pending)],
            [("scrape_html", page, {**page, "status": "success", "markdown": "Hi"})],
            [
                (
                    "scrape_html",
                    page,
                    {
                        "status": "success",
                        "url": "https://example.com/",
                        "html": "<p>Wrong</p>",
                    },
                )
            ],
        ]
        for turns in cases:
            with self.subTest(turns=turns), self.assertRaises(ValueError):
                await run_agent.inspect_events(
                    events([("google_search", ARGS, SUCCESS), *turns], "done"),
                    "custom",
                    None,
                )

    @patch.dict("os.environ", {"SCRAPELESS_API_KEY": "fixture"}, clear=True)
    @patch("asyncio.sleep", new_callable=AsyncMock)
    async def test_agent_polls_only_result_tools_and_stops(self, sleep):
        from scrapeless_google_adk.research_agent import _after_tool

        args = {"task_id": "job"}
        pending = {**args, "status": "pending"}
        tool = SimpleNamespace(
            name="crawl_start", run_async=AsyncMock(return_value=pending)
        )
        await _after_tool(tool, args, None, pending)
        tool.run_async.assert_not_awaited()
        tool.name = "crawl_result"
        self.assertEqual(await _after_tool(tool, args, None, pending), pending)
        self.assertEqual(tool.run_async.await_count, 12)
        tool.run_async.assert_awaited_with(args=args, tool_context=None)
        tool.name = "ai_scraper_result"
        done = {**args, "status": "success", "answer": "27"}
        tool.run_async = AsyncMock(side_effect=[pending, done])
        self.assertEqual(await _after_tool(tool, args, None, pending), done)
        self.assertEqual(tool.run_async.await_count, 2)

    @patch.dict("os.environ", {"SCRAPELESS_API_KEY": "fixture"}, clear=True)
    def test_page_tools_require_a_user_supplied_url(self):
        from scrapeless_google_adk.research_agent import _check_url

        url = "https://example.org/docs"
        content = SimpleNamespace(parts=[SimpleNamespace(text=f"Read {url}.")])
        context = SimpleNamespace(user_content=content)
        for name in ("scrape_markdown", "scrape_html"):
            tool = SimpleNamespace(name=name)
            self.assertIsNone(_check_url(tool, {"url": url}, context))
            for other in (
                "https://example.org/",
                url + "?extra=1",
                "https://example.net/",
            ):
                self.assertEqual(
                    _check_url(tool, {"url": other}, context)["status"], "error"
                )
        self.assertIsNone(
            _check_url(SimpleNamespace(name="google_search"), {}, context)
        )

    @patch.dict("os.environ", {"SCRAPELESS_API_KEY": "fixture"}, clear=True)
    def test_site_discovery_needs_explicit_scope(self):
        from scrapeless_google_adk.research_agent import _check_url

        tool = SimpleNamespace(name="crawl_start")
        url = "https://example.org/docs"

        def check(text):
            content = SimpleNamespace(parts=[SimpleNamespace(text=text)])
            return _check_url(
                tool, {"url": url, "limit": 2}, SimpleNamespace(user_content=content)
            )

        for text in (
            f"Read {url}",
            f"Use scrape_start for {url}",
            f"Do not crawl {url}",
            f"crawl_start {url} limit=1",
            f"crawl_start {url}/other",
        ):
            self.assertEqual(check(text)["status"], "error")
        self.assertIsNone(check(f"crawl_start {url} limit=2"))
        self.assertIsNone(check(f"Crawl the site {url}"))

    @patch.dict("os.environ", {"SCRAPELESS_API_KEY": "fixture"}, clear=True)
    def test_tool_scope_is_local_and_includes_lookups(self):
        from scrapeless_google_adk.research_agent import root_agent

        def scope(*names):
            return {t.name for t in run_agent.restricted_agent(root_agent, names).tools}

        self.assertEqual(scope("scrape_start"), {"scrape_start", "scrape_result"})
        self.assertEqual(
            scope("shopping_search", "scrape_markdown"),
            {"shopping_search", "search_result", "scrape_markdown"},
        )
        self.assertEqual(len(root_agent.tools), 20)
        with self.assertRaises(ValueError):
            scope()

    @patch.dict("os.environ", {"SCRAPELESS_API_KEY": "fixture"}, clear=True)
    @patch("asyncio.sleep", new_callable=AsyncMock)
    async def test_amazon_lookup_reuses_original_id_and_limit(self, sleep):
        from scrapeless_google_adk.research_agent import _after_tool

        start = SimpleNamespace(name="amazon_scrape", run_async=AsyncMock())
        pending = {"task_id": "job", "limit": 3, "status": "pending"}
        done = {"task_id": "job", "status": "success", "data": ["item"]}
        lookup = AsyncMock(side_effect=[pending, done])
        with patch("scrapeless_google_adk.source_result") as result:
            result.return_value.run_async = lookup
            self.assertEqual(await _after_tool(start, {}, None, pending), done)
            self.assertEqual(lookup.await_count, 2)
            for call in lookup.await_args_list:
                self.assertEqual(call.kwargs["args"], {"task_id": "job", "limit": 3})
            start.run_async.assert_not_awaited()
            await _after_tool(start, {}, None, done)
            result.assert_called_once()

    def test_amazon_operations_are_constrained(self):
        from scrapeless_google_adk import amazon_scrape

        schema = (
            amazon_scrape(api_key="fixture")._get_declaration().parameters_json_schema
        )
        self.assertEqual(
            set(schema["properties"]["operation"]["enum"]),
            {"keywords", "product", "seller", "rufus"},
        )

    async def test_never_infer_liters_from_model_number(self):
        data = {
            "status": "success",
            "results": [
                {**ROWS[0], "title": "Travel Pack 30L"},
                {**ROWS[1], "title": "Ruckpack 30 Pack XS - XL"},
            ],
        }
        turns = [("shopping_search", ARGS, data)]
        note = "Both are 30L [S1] and [S2]."
        await self.agent(turns, note)
        for filename in ("report.md", "analysis.json"):
            text = (self.folder / filename).read_text()
            self.assertNotIn("Both are", text)
            self.assertIn("capacity unverified", text)
            self.assertIn("Travel Pack 30L", text)
        with redirect_stdout(io.StringIO()) as log:
            await run_agent.inspect_events(events(turns, note), "custom", None)
        self.assertNotIn("Both are", log.getvalue())
        self.assertIn("https://example.com/two", log.getvalue())

    def test_generated_comparison_with_unsupported_capacity(self):
        rows = listings.prepare(ROWS, listings.QUERY)
        listings.write_report(
            self.folder, rows, "Both packs have a 30-liter capacity [S1] [S2]"
        )
        text = (self.folder / "report.md").read_text()
        self.assertNotIn("30-liter", text)
        self.assertIn("capacity unverified", text)
        self.assertNotIn(
            "$85", listings.evidence_note(rows, "[S1] $85 vs [S2]", agent=True)
        )

    def test_screened_duplicates_and_placeholders_do_not_create_prices(self):
        query = "Apple AirPods 4"
        rows = listings.prepare(
            [
                {"id": "S1", "excluded": "model not in title"},
                {**ROWS[0], "id": "S2", "title": "AirPods 4"},
                {**ROWS[0], "id": "S3", "title": "AirPods 4"},
                {**ROWS[1], "id": "S4", "title": "AirPods 4 non-ANC"},
            ],
            query,
        )
        self.assertEqual([r["id"] for r in listings.comparable(rows)], ["S2", "S4"])
        self.assertEqual(rows[0]["excluded"], "model not in title")
        self.assertEqual(rows[-1]["variant"], "unspecified")
        self.assertTrue(listings.title_check(query + " ANC", "Apple AirPods 4")[0])

    async def test_required_tools_succeed_together(self):
        url = "https://example.org/"
        turns = [
            ("shopping_search", ARGS, SUCCESS),
            (
                "scrape_markdown",
                {"url": url},
                {"status": "success", "url": url, "markdown": "Source"},
            ),
        ]
        await run_agent.inspect_events(
            events(turns, "done"),
            "custom",
            None,
            required={"shopping_search", "scrape_markdown"},
        )

    def test_screen_parts_and_volume_in_both_comparisons(self):
        cases = [
            ("Apple AirPods 4", "Silicone Protective Cover for Apple AirPods 4", False),
            ("Apple AirPods 4", "Apple AirPods 4 Left Earbud Only", False),
            ("AirPods 4", "Single Right AirPods 4", False),
            ("AirPods 4", "Right AirPod for AirPods 4", False),
            ("AirPods 4", "AirPods 4 with USB-C Charging Case", True),
            ("40L carry-on backpack", "Travel Backpack 15L", False),
            ("40 L carry-on backpack", "Travel Backpack 15 litres", False),
            ("40-liter backpack", "15-Liter Backpack", False),
            ("40L backpack", "Convertible Backpack 15L / 40L", False),
            ("40L backpack", "Carry-on Backpack 40 liters", True),
            ("40 L backpack", "40L travel backpack", True),
            ("30L backpack", "Backpack 30.5L", False),
        ]
        for query, title, expected in cases:
            with self.subTest(title=title, query=query):
                raw = [{**ROWS[0], "title": title}]
                rows = listings.prepare(raw, query)
                self.assertEqual(bool(listings.comparable(rows)), expected)
                data = listings.screen_shopping(
                    SimpleNamespace(name="shopping_search"),
                    {"query": query},
                    None,
                    {"status": "success", "results": raw},
                )
                self.assertEqual("price" in data["results"][0], expected)

    def test_each_amount_must_have_one_matching_source(self):
        rows = listings.prepare(ROWS)
        for note in (
            "Offer [S1] $109 and second [S2] $85",
            "Offer [S1] USD 109.00 and second [S2] 85 USD",
            "Offer [S1] $ 109\n[S2] $85",
            "Offer [S1] 109 USD\n[S2] 85 USD",
            "Compare [S1] and [S2]\nPrice $85",
            "Offer [S1] at a price of 109\nOffer [S2] costs 85 dollars",
            "Offer [S1] $85 and [S2] $109",
            "Presented at 109 for [S1] and at 85 for [S2]",
        ):
            with self.subTest(note=note), self.assertRaises(ValueError):
                listings.validate_note(note, rows)
        listings.validate_note("Offer [S1] $85.00\nOffer [S2] 109 USD", rows)
        listings.validate_note("Compare [S1] with [S2]", rows)

    def test_invalid_analysis(self):
        rows = listings.prepare(ROWS)
        for note in (
            "",
            "[S1] [S7]",
            "[S1] [S2] https://example.com/",
            "Price $109 [S1]\n$85 [S2]",
            "Price $150 [S1] [S2]",
        ):
            with self.assertRaises(ValueError):
                listings.write_report(self.folder, rows, note)

    def test_exact_duplicates_and_unpriced_rows(self):
        rows = listings.prepare(
            [
                ROWS[0],
                {**ROWS[0], "position": 5},
                ROWS[1],
                {"title": "Pack", "price": "$15-$25", "link": "https://example.com/"},
                {"title": "Other", "price": "$30", "link": "javascript:void(0)"},
            ]
        )
        self.assertEqual([r["id"] for r in rows], ["S1", "S3", "S4", "S5"])
        self.assertEqual(len(listings.comparable(rows)), 2)
        self.assertEqual(listings.csv_value(" =1+2"), "' =1+2")

    @patch.object(compare, "call")
    async def test_resumes_original_search(self, call):
        listings.save(
            self.folder / "search-task.json", {"args": ARGS, "task_id": "job"}
        )
        call.return_value = SUCCESS
        await compare.search(self.folder, None)
        call.assert_awaited_once_with(
            compare.search_result, task_id="job", shopping=True, limit=3
        )
        with self.assertRaises(ValueError):
            await compare.search(self.folder, None)

    @patch.object(compare, "call")
    async def test_ai_resume_and_page(self, call):
        rows = listings.prepare(ROWS)
        call.return_value = {
            "status": "success",
            "markdown": "Pack XS - XL $85.00",
            "url": "https://example.com/",
        }
        await compare.page(self.folder, rows, "S1", "https://example.com/")
        listings.save(self.folder / "ai-task.json", {"task_id": "job"})
        call.return_value = {"status": "success", "answer": "Compare [S1] vs [S2]"}
        await compare.report(self.folder, rows)
        call.assert_awaited_with(compare.ai_scraper_result, task_id="job")
        self.assertIn(
            "Exact listed price: True", (self.folder / "report.md").read_text()
        )
        with self.assertRaises(ValueError):
            await compare.report(self.folder, rows)
