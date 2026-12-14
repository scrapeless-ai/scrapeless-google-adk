"""Run one ADK turn and print tool outcomes alongside the final answer."""

import asyncio
import sys

from google.adk.agents.run_config import RunConfig
from google.adk.runners import InMemoryRunner
from google.genai import types
from research_agent import root_agent

DEFAULT_PROMPT = (
    "Use shopping_search once for 'travel backpack 30L' in the US, in English, "
    "with limit 3. Compare the returned titles, sellers and listed prices. "
    "Cite each product link and flag missing information."
)


async def main(prompt: str) -> None:
    async with InMemoryRunner(agent=root_agent, app_name="research_agent") as runner:
        session = await runner.session_service.create_session(
            app_name=runner.app_name, user_id="local"
        )
        message = types.Content(role="user", parts=[types.Part(text=prompt)])
        succeeded = False
        answer = ""
        async for event in runner.run_async(
            user_id=session.user_id,
            session_id=session.id,
            new_message=message,
            run_config=RunConfig(max_llm_calls=5),
        ):
            for call in event.get_function_calls():
                print(f"Calling {call.name} with {call.args}", flush=True)
            for response in event.get_function_responses():
                data = response.response or {}
                print(f"{response.name}: {data.get('status', 'unknown')}", flush=True)
                for row in data.get("results", []):
                    print(
                        "  ",
                        row.get("title"),
                        row.get("price", ""),
                        row.get("source", ""),
                    )
                if data.get("error"):
                    print(data["error"])
                if data.get("status") == "pending":
                    print("Pending task:", data["task_id"])
                succeeded |= data.get("status") == "success"
            if event.is_final_response() and event.content:
                answer = "".join(
                    p.text or "" for p in event.content.parts or [] if not p.thought
                )
        print(answer)
        if not succeeded or not answer.strip():
            raise SystemExit("Expected both a successful tool call and a final answer.")


if __name__ == "__main__":
    asyncio.run(main(" ".join(sys.argv[1:]) or DEFAULT_PROMPT))
