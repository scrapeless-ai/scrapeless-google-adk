import csv
import io
import sys
import unittest
from contextlib import redirect_stdout
from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace
from unittest.mock import patch

with patch.object(
    sys, "path", [str(Path(__file__).resolve().parents[1] / "examples"), *sys.path]
):
    import compare
    import listings
    import run_agent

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

    @patch("compare.call")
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

    @patch("compare.call")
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
