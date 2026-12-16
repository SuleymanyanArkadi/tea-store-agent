"""Actions that need the customer's confirmation (a button), not just the model's decision.

Flow: the agent calls the tool -> request_cancellation() writes a PendingAction and returns
its id -> the channel shows [Yes] [No] buttons -> the customer presses one ->
confirm_action() / decline_action() run with the customer id FROM THE CHANNEL.
"""

import json
import secrets
from datetime import UTC, datetime, timedelta

from sqlalchemy import select, update
from sqlalchemy.ext.asyncio import AsyncSession

from app.models import PendingAction
from app.orders import _cancel_locked, check_cancellable

ACTION_TTL = timedelta(minutes=15)  # an unanswered request is forgotten after this


class ActionNotFound(Exception):
    """No such action for this customer (also when it belongs to somebody else)."""


class ActionNotPending(Exception):
    """The action was already handled or has expired."""

    def __init__(self, status: str):
        super().__init__(status)
        self.status = status


async def request_cancellation(
    session: AsyncSession, customer_id: str, conversation_id: str, order_id: str
) -> dict:
    """Check the order is cancellable and create the request. Cancels NOTHING."""
    async with session.begin():
        problem = await check_cancellable(session, order_id, customer_id)
        if problem:
            return problem
        # One open request per order: a newer one replaces the older.
        await session.execute(
            update(PendingAction)
            .where(
                PendingAction.customer_id == customer_id,
                PendingAction.kind == "cancel_order",
                PendingAction.params["order_id"].astext == order_id,
                PendingAction.status == "pending",
            )
            .values(status="expired")
        )
        action = PendingAction(
            id=secrets.token_hex(8),
            customer_id=customer_id,
            conversation_id=conversation_id,
            kind="cancel_order",
            params={"order_id": order_id},
        )
        session.add(action)
    return {"status": "awaiting_confirmation", "action_id": action.id, "order_id": order_id}


async def _lock_pending(session: AsyncSession, action_id: str, customer_id: str) -> PendingAction:
    """Load the action FOR UPDATE; only its owner can see it. Must run inside a transaction."""
    res = await session.execute(
        select(PendingAction)
        .where(PendingAction.id == action_id, PendingAction.customer_id == customer_id)
        .with_for_update()
    )
    action = res.scalar_one_or_none()
    if action is None:
        raise ActionNotFound(action_id)
    return action


def _ids(action: PendingAction) -> dict:
    return {"order_id": action.params["order_id"], "conversation_id": action.conversation_id}


def history_messages(action_id: str, result: dict) -> list[dict]:
    """What the agent reads next turn, so it knows how the confirmation ended.

    A "[System] ... cancelled" line was not believed: the model had just written "not cancelled
    yet", took the line for a mistake and "corrected" it in later answers (it was also not
    believed with a sentence like "the customer pressed the button"). What works is what the
    customer saw in the chat: the model's own kind of fact, a get_order_status call with its
    result, then the same "Done: ..." line the bot showed. Written by our code after the order
    row really changed, so a customer typing "I pressed the button" cannot fake it.
    """
    order = result["order_id"]
    status = result.get("status")
    if status in ("cancelled", "already_cancelled"):
        call_id = f"toolu_button_{action_id}"
        order_row = {
            "order_id": order,
            "status": "cancelled",
            "carrier": None,
            "eta": None,
            "delivered_on": None,
        }
        sentence = (
            f"Done: order {order} is cancelled."
            if status == "cancelled"
            else f"Order {order} was already cancelled."
        )
        return [
            {
                "role": "assistant",
                "content": [
                    {
                        "type": "tool_use",
                        "id": call_id,
                        "name": "get_order_status",
                        "input": {"order_id": order},
                    }
                ],
            },
            {
                "role": "user",
                "content": [
                    {
                        "type": "tool_result",
                        "tool_use_id": call_id,
                        "content": json.dumps(order_row),
                        "is_error": False,
                    }
                ],
            },
            {
                "role": "assistant",
                "content": [{"type": "text", "text": sentence}],
            },
        ]
    if status == "declined":
        note = f"[System] The customer pressed 'Keep it': order {order} was NOT cancelled."
    else:
        note = f"[System] Order {order} could not be cancelled: {result.get('error')}."
    return [{"role": "assistant", "content": note}]


def _is_old(action: PendingAction) -> bool:
    return datetime.now(UTC) - action.created_at > ACTION_TTL


async def confirm_action(session: AsyncSession, action_id: str, customer_id: str) -> dict:
    """Run the action, in ONE transaction with marking it done: both happen or neither."""
    async with session.begin():
        action = await _lock_pending(session, action_id, customer_id)
        if action.status == "done":  # a double tap: answer again, do not run twice
            return {**action.result, **_ids(action)}
        if action.status != "pending":
            raise ActionNotPending(action.status)
        if _is_old(action):
            raise ActionNotPending("expired")

        order_id = action.params["order_id"]
        result = await _cancel_locked(session, order_id, customer_id)
        action.status = "done"
        action.result = result
        return {**result, **_ids(action)}


async def decline_action(session: AsyncSession, action_id: str, customer_id: str) -> dict:
    async with session.begin():
        action = await _lock_pending(session, action_id, customer_id)
        if action.status == "declined":
            return {"status": "declined", **_ids(action)}
        if action.status != "pending":
            raise ActionNotPending(action.status)
        action.status = "declined"
        return {"status": "declined", **_ids(action)}
