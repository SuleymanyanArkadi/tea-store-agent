"""Lesson 3: the agent loop.

In lesson 2 we handled ONE tool call by hand. Real questions need several steps:
  "Where is my order T-1002, and how long does delivery to Germany usually take?"
The model may ask for two tools at once, or ask for one, read the result, then ask for another.
So we need a LOOP: ask the model -> run what it requests -> send results -> repeat
until it answers with plain text.

Run:  uv run python lessons/lesson3_agent_loop.py
Try:
  1. "Where is my order T-1002, and how long does delivery to Germany usually take?"
  2. "Check orders T-1001, T-1002 and T-1003."          (several calls in one reply)
  3. "Check order ABC"                                   (what should happen?)
"""

import json
import os

from anthropic import Anthropic
from dotenv import load_dotenv
from pydantic import BaseModel, ValidationError

load_dotenv()

MAX_STEPS = 6  # a safety fuse: an agent must never loop forever (and spend your money)

ORDERS = {
    "T-1001": {"status": "delivered", "delivered_on": "2026-11-28"},
    "T-1002": {"status": "shipped", "carrier": "DHL", "eta": "2026-12-10"},
    "T-1003": {"status": "processing"},
}
DELIVERY_DAYS = {"armenia": "5-8", "germany": "3-5", "usa": "7-12"}

SYSTEM_PROMPT = (
    "You are a friendly assistant of the tea shop 'Leaf & Cup'. "
    "Use the tools for facts about orders and delivery; never guess."
)


class OrderArgs(BaseModel):
    order_id: str


class DeliveryArgs(BaseModel):
    country: str


def get_order_status(args: OrderArgs) -> dict:
    return ORDERS.get(args.order_id, {"error": "order not found"})


def get_delivery_time(args: DeliveryArgs) -> dict:
    days = DELIVERY_DAYS.get(args.country.strip().lower())
    return {"business_days": days} if days else {"error": "we do not deliver there"}


# TODO 1: a registry: tool name -> (args model, function). One place to add new tools later.
REGISTRY: dict = {
    "get_order_status": (OrderArgs, get_order_status),
    "get_delivery_time": (DeliveryArgs, get_delivery_time),
}

# TODO 2: the tools list for the model. Write the two descriptions so the model knows WHEN
# to use each. (Tip: you can build the schema from the model: OrderArgs.model_json_schema())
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


def run_tool(name: str, raw_input: dict) -> tuple[str, bool]:
    """Run one tool. Return (text for the model, is_error).

    TODO 3: unknown tool name -> error text; invalid arguments (ValidationError) -> error text
    that explains the problem; otherwise run the function and return json.dumps(result).
    Never let an exception escape: the model can read an error and fix itself.
    """
    if name not in REGISTRY:
        return f"Error: unknown tool '{name}'", True
    args_model, func = REGISTRY[name]
    try:
        args = args_model.model_validate(raw_input)
    except ValidationError as e:
        return f"Error: invalid arguments for tool '{name}': {e}", True
    try:
        result = func(args)
        return json.dumps(result), False
    except Exception as e:
        return f"Error: tool '{name}' raised an exception: {e}", True


def answer(client: Anthropic, history: list[dict]) -> str:
    """Run the loop until the model gives a final text answer."""
    for _ in range(MAX_STEPS):
        response = client.messages.create(
            model=os.environ["MODEL"],
            max_tokens=1000,
            system=SYSTEM_PROMPT,
            tools=TOOLS,
            messages=history,
        )
        history.append({"role": "assistant", "content": response.content})

        # TODO 4: if response.stop_reason != "tool_use": return the text of the text blocks.
        # Otherwise: for EVERY block of type "tool_use" run_tool(...) and collect
        # {"type": "tool_result", "tool_use_id": ..., "content": ..., "is_error": ...}.
        # Add ALL results in ONE user message, then loop again.
        if response.stop_reason != "tool_use":
            return "\n".join(block.text for block in response.content if block.type == "text")
        else:
            tool_results = []
            for block in response.content:
                if block.type == "tool_use":
                    result_text, is_error = run_tool(block.name, block.input)
                    tool_results.append({
                        "type": "tool_result",
                        "tool_use_id": block.id,
                        "content": result_text,
                        "is_error": is_error
                    })
            history.append({"role": "user", "content": tool_results})

    return "Sorry, I could not finish this request. A human will follow up."  # fuse blew


def main() -> None:
    client = Anthropic()
    history: list[dict] = []
    while True:
        text = input("You: ").strip()
        if text in {"", "quit", "exit"}:
            break
        history.append({"role": "user", "content": text})
        print("Assistant:", answer(client, history))


if __name__ == "__main__":
    main()
