"""The agent from lesson 5, moved into the app so the API can use it."""

import asyncio
import json
import logging

from anthropic import AsyncAnthropic
from pydantic import BaseModel, Field, ValidationError

from app.config import settings
from app.db import SessionLocal
from app.knowledge import search
from app.orders import get_order

logger = logging.getLogger(__name__)

MAX_STEPS = 6  # a safety fuse: an agent must never loop forever (and spend your money)

DELIVERY_DAYS = {"armenia": "5-8", "germany": "3-5", "usa": "7-12"}

SYSTEM_PROMPT = (
    "You are a friendly assistant of the tea shop 'Leaf & Cup'. "
    "Use the tools for facts about orders and delivery; never guess. "
    "For questions about shop policies (delivery, returns, payment, brewing, storage), "
    "call search_knowledge and answer only from the fragments it returns. "
    "Some fragments may be irrelevant: use only those that answer the question. "
    "End such answers with the source, for example: (source: returns.md). "
    "If the fragments do not answer the question, say that you do not have this "
    "information. Never guess policies, prices or delivery times."
)


class OrderArgs(BaseModel):
    order_id: str


class DeliveryArgs(BaseModel):
    country: str


class KnowledgeSearchArgs(BaseModel):
    query: str = Field(min_length=1)


async def get_order_status(args: OrderArgs) -> dict:
    async with SessionLocal() as session:
        order = await get_order(session, args.order_id)
        if not order:
            return {"error": "order not found"}
        return {
            "order_id": order.id,
            "status": order.status,
            "carrier": order.carrier,
            "eta": str(order.eta) if order.eta else None,
            "delivered_on": str(order.delivered_on) if order.delivered_on else None,
        }


async def get_delivery_time(args: DeliveryArgs) -> dict:
    days = DELIVERY_DAYS.get(args.country.strip().lower())
    return {"business_days": days} if days else {"error": "we do not deliver there"}


async def search_knowledge(args: KnowledgeSearchArgs) -> list[dict]:
    async with SessionLocal() as session:
        chunks = await search(session, args.query)
        return chunks if chunks else [{"error": "no relevant knowledge found"}]


REGISTRY: dict = {
    "get_order_status": (OrderArgs, get_order_status),
    "get_delivery_time": (DeliveryArgs, get_delivery_time),
    "search_knowledge": (KnowledgeSearchArgs, search_knowledge),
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
    },
    {
        "name": "search_knowledge",
        "description": (
            "Search the shop's knowledge base. Use it for any question about delivery, "
            "returns, refunds, payment, brewing, storage or caffeine. Returns up to 4 "
            "text fragments, each with its source file. Do not use it for order status."
        ),
        "input_schema": KnowledgeSearchArgs.model_json_schema(),
    },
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
            model=settings.model,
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
