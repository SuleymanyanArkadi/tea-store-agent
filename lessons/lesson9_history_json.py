"""Lesson 9, experiment: can the model's reply be stored as JSON and sent back later?

Run:  uv run python -m lessons.lesson9_history_json
Costs a few cents (4 short API calls). Needs the database (an order lookup).

Plan: ask something that makes the model call a tool, then try to store the assistant
message as JSON in different ways and send the stored history back to the API.
"""

import asyncio
import json

from anthropic import AsyncAnthropic

from app import agent
from app.config import settings

CTX = agent.RequestContext("tg-100", "exp")


async def call(client, history) -> object:
    return await client.messages.create(
        model=settings.model,
        max_tokens=300,
        system=agent.SYSTEM_PROMPT,
        tools=agent.TOOLS,
        messages=history,
    )


def serializers():
    return {
        "A: block.model_dump()": lambda b: b.model_dump(),
        "B: block.model_dump(exclude_none=True)": lambda b: b.model_dump(exclude_none=True),
        "C: block.model_dump(mode='json', exclude_none=True)": lambda b: b.model_dump(
            mode="json", exclude_none=True
        ),
    }


async def main() -> None:
    client = AsyncAnthropic(api_key=settings.anthropic_api_key)
    history = [{"role": "user", "content": "Where is my order T-1002?"}]
    first = await call(client, history)

    print("1) What the model sent back (response.content):")
    for block in first.content:
        print(f"   {type(block).__name__}")

    print("\n2) What each block looks like after model_dump():")
    for block in first.content:
        print(f"   {type(block).__name__}: {block.model_dump()}")

    # run the tool(s) the model asked for, like the agent loop does
    results = []
    for block in first.content:
        if block.type == "tool_use":
            text, is_error = await agent.run_tool(block.name, block.input, CTX)
            results.append(
                {"type": "tool_result", "tool_use_id": block.id, "content": text, "is_error": is_error}
            )

    print("\n3) Store as JSON, send back to the API (the real test):")
    for name, dump in serializers().items():
        stored = json.dumps([dump(b) for b in first.content])  # <- what would go to the database
        restored = json.loads(stored)  # <- what we would read from the database
        history2 = [
            history[0],
            {"role": "assistant", "content": restored},
            {"role": "user", "content": results},
        ]
        try:
            final = await call(client, history2)
            answer = next((b.text for b in final.content if b.type == "text"), "(no text)")
            print(f"   OK    {name}\n         -> {answer[:80]!r}")
        except Exception as e:  # noqa: BLE001 - we want to SEE every kind of failure
            print(f"   FAIL  {name}\n         -> {type(e).__name__}: {str(e)[:200]}")


asyncio.run(main())
