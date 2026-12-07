"""Lesson 5: Async agent.

Run:  uv run python lessons/lesson5_async_agent.py
Try:
  1. "Where is my order T-1002, and how long does delivery to Germany usually take?"
  2. "Check orders T-1001, T-1002 and T-1003."          (several calls in one reply)
  3. "Check order ABC"                                   (what should happen?)
"""

import asyncio
import json
import logging
import os

from anthropic import AsyncAnthropic
from dotenv import load_dotenv
from pydantic import BaseModel, ValidationError

from app.db import SessionLocal
from app.orders import get_order

load_dotenv()
logger = logging.getLogger(__name__)

MAX_STEPS = 6  # a safety fuse: an agent must never loop forever (and spend your money)

DELIVERY_DAYS = {"armenia": "5-8", "germany": "3-5", "usa": "7-12"}

SYSTEM_PROMPT = (
    "You are a friendly assistant of the tea shop 'Leaf & Cup'. "
    "Use the tools for facts about orders and delivery; never guess."
)


class OrderArgs(BaseModel):
    order_id: str


class DeliveryArgs(BaseModel):
    country: str


async def get_order_status(args: OrderArgs) -> dict:
    async with SessionLocal() as session:
        order = await get_order(session, args.order_id)
        if not order:
            return {"error": "order not found"}
        return {"order_id": order.id, "status": order.status, "carrier": order.carrier, "eta": str(order.eta) if order.eta else None, "delivered_on": str(order.delivered_on) if order.delivered_on else None}


async def get_delivery_time(args: DeliveryArgs) -> dict:
    days = DELIVERY_DAYS.get(args.country.strip().lower())
    return {"business_days": days} if days else {"error": "we do not deliver there"}


REGISTRY: dict = {
    "get_order_status": (OrderArgs, get_order_status),
    "get_delivery_time": (DeliveryArgs, get_delivery_time),
}

TOOLS: list[dict] = [
    {
        "name": "get_order_status",
        "description": (
            "Get the status of an order. "
            "The input is a JSON object with one property: 'order_id' (string). "
            "Return the order status as a JSON object, or an error if not found."
        ),
        "input_schema": OrderArgs.model_json_schema(),
    },
    {
        "name": "get_delivery_time",
        "description": (
            "Get the estimated delivery time to a country. "
            "The input is a JSON object with one property: 'country' (string). "
            "Return the estimated delivery time in business days, or an error if we do not deliver there."
        ),
        "input_schema": DeliveryArgs.model_json_schema(),
    }
]


async def run_tool(name: str, raw_input: dict) -> tuple[str, bool]:
    """Run one tool. Return (text for the model, is_error)."""

    if name not in REGISTRY:
        return f"Error: unknown tool '{name}'", True
    args_model, func = REGISTRY[name]
    try:
        args = args_model.model_validate(raw_input)
    except ValidationError as e:
        return f"Error: invalid arguments for tool '{name}': {e}", True
    try:
        result = await func(args)
        return json.dumps(result), False
    except Exception as e:
        logger.exception("tool %s failed", name)  # we see the real error and traceback
        return f"Error: tool '{name}' raised an exception: {e}", True


async def answer(client: AsyncAnthropic, history: list[dict]) -> str:
    """Run the loop until the model gives a final text answer."""
    for _ in range(MAX_STEPS):
        response = await client.messages.create(
            model=os.environ["MODEL"],
            max_tokens=1000,
            system=SYSTEM_PROMPT,
            tools=TOOLS,
            messages=history,
        )
        history.append({"role": "assistant", "content": response.content})

        if response.stop_reason != "tool_use":
            return "\n".join(block.text for block in response.content if block.type == "text")
        else:
            # 1) pick only the tool requests from the model's reply
            tool_calls = [block for block in response.content if block.type == "tool_use"]
            # 2) run them all AT THE SAME TIME; results come back in the same order
            outcomes = await asyncio.gather(
                *[run_tool(call.name, call.input) for call in tool_calls]
            )
            # 3) pair every request with its result (zip walks both lists together)
            tool_results = [
                {
                    "type": "tool_result",
                    "tool_use_id": call.id,
                    "content": result_text,
                    "is_error": is_error,
                }
                for call, (result_text, is_error) in zip(tool_calls, outcomes)
            ]
            history.append({"role": "user", "content": tool_results})

    return "Sorry, I could not finish this request. A human will follow up."  # fuse blew


async def main() -> None:
    client = AsyncAnthropic()
    history: list[dict] = []
    while True:
        text = input("You: ").strip()
        if text in {"", "quit", "exit"}:
            break
        history.append({"role": "user", "content": text})
        print("Assistant:", await answer(client, history))


if __name__ == "__main__":
    logging.basicConfig(level=logging.WARNING)
    asyncio.run(main())
