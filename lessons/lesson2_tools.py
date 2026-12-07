"""Lesson 2: tools (function calling). This is where a chat becomes an agent.

The model cannot look at your database. But you can TELL it that a function exists.
When it needs the function, it does not run it: it replies "please call get_order_status
with order_id=T-1002". YOUR code runs the function and sends the result back.

Run:  uv run python lessons/lesson2_tools.py
Try:  "Where is my order T-1002?"   then   "Where is my order T-9999?"   then   "Hi!"
"""

import os

from anthropic import Anthropic
from dotenv import load_dotenv
from pydantic import BaseModel

load_dotenv()

# A fake "database". In lesson 4 it becomes a real PostgreSQL table.
ORDERS = {
    "T-1001": {"status": "delivered", "delivered_on": "2026-11-28"},
    "T-1002": {"status": "shipped", "carrier": "DHL", "eta": "2026-12-10"},
    "T-1003": {"status": "processing"},
}

SYSTEM_PROMPT = (
    "You are a friendly assistant of the tea shop 'Leaf & Cup'. "
    "Use the tools to check orders; never guess an order status."
)

# TODO 1: describe the tool for the model: a dict with "name", "description" and
# "input_schema" (a JSON Schema: an object with one required string property "order_id").
# The DESCRIPTION is what the model reads to decide when to call it: write it carefully.
TOOLS: list[dict] = [
    {
        "name": "get_order_status",
        "description": (
            "Get the status of an order. "
            "The input is a JSON object with one property: 'order_id' (string). "
            "Return the order status as a JSON object, or an error if not found."
        ),
        "input_schema": {
            "type": "object",
            "properties": {"order_id": {"type": "string"}},
            "required": ["order_id"],
        },
    }
]


class OrderArgs(BaseModel):
    """What the model is allowed to send us. Never trust it blindly: validate."""

    order_id: str


def get_order_status(order_id: str) -> dict:
    # TODO 2: return the order from ORDERS, or {"error": "order not found"} if it is missing.
    return ORDERS.get(order_id, {"error": "order not found"})


def main() -> None:
    client = Anthropic()
    history: list[dict] = []

    while True:
        text = input("You: ").strip()
        if text in {"", "quit", "exit"}:
            break
        history.append({"role": "user", "content": text})

        response = client.messages.create(
            model=os.environ["MODEL"],
            max_tokens=1000,
            system=SYSTEM_PROMPT,
            tools=TOOLS,
            messages=history,
        )

        # When the model wants a tool, response.stop_reason == "tool_use" and
        # response.content contains blocks of type "tool_use" (with .id, .name, .input).
        # TODO 3: if the model asked for a tool:
        #   a) append the model's whole reply to history:
        #        {"role": "assistant", "content": response.content}
        #   b) validate block.input with OrderArgs, run get_order_status
        #   c) append a USER message whose content is a list with a block:
        #        {"type": "tool_result", "tool_use_id": block.id, "content": <result as text>}
        #   d) call the model again with the longer history to get the final answer
        # Print the final text. (Lesson 3 turns this into a proper loop.)
        if response.stop_reason == "tool_use":
            history.append({"role": "assistant", "content": response.content})
            tool_use_block = next(
                block for block in response.content if block.type == "tool_use"
            )
            args = OrderArgs.model_validate(tool_use_block.input)
            result = get_order_status(args.order_id)
            history.append(
                {
                    "role": "user",
                    "content": [
                        {
                            "type": "tool_result",
                            "tool_use_id": tool_use_block.id,
                            "content": str(result),
                        }
                    ],
                }
            )
            response = client.messages.create(
                model=os.environ["MODEL"],
                max_tokens=1000,
                system=SYSTEM_PROMPT,
                tools=TOOLS,
                messages=history,
            )
        print("Assistant:", response.content[0].text)  # works only when NO tool was used!
        history.append({"role": "assistant", "content": response.content[0].text})


if __name__ == "__main__":
    main()
