from datetime import UTC, datetime

from sqlalchemy import func, select, text

from app.models import Message


class ConversationChanged(Exception):
    """Another request added messages to this conversation while we were working."""


async def load_history(session, customer_id, conversation_id) -> list[dict]:
    messages = await session.execute(
        select(Message)
        .where(Message.customer_id == customer_id, Message.conversation_id == conversation_id)
        .order_by(Message.id)
    )

    history: list[dict] = []
    for m in messages.scalars():
        history.append({"role": m.role, "content": m.content})

    return history


async def count_user_messages_today(session, customer_id: str) -> int:
    """How many messages the customer typed since 00:00 UTC (tool results are not counted)."""
    start_of_day = datetime.now(UTC).replace(hour=0, minute=0, second=0, microsecond=0)
    result = await session.execute(
        select(func.count())
        .select_from(Message)
        .where(
            Message.customer_id == customer_id,
            Message.role == "user",
            func.jsonb_typeof(Message.content) == "string",  # a typed text, not a tool result
            Message.created_at >= start_of_day,
        )
    )
    return result.scalar_one()


async def save_messages(
    session,
    customer_id,
    conversation_id,
    messages: list[dict],
    expected_count: int | None = None,
) -> None:
    """Append messages to a conversation.

    expected_count: how many messages the conversation had when we loaded it. If it is given
    and the number in the database is different, somebody else wrote in the meantime:
    we save nothing and raise ConversationChanged.
    """
    # Only one writer per conversation at a time. The lock is released by commit/rollback.
    await session.execute(
        text("SELECT pg_advisory_xact_lock(hashtextextended(:key, 0))"),
        {"key": f"{customer_id}:{conversation_id}"},
    )

    if expected_count is not None:
        current = (
            await session.execute(
                select(func.count())
                .select_from(Message)
                .where(
                    Message.customer_id == customer_id, Message.conversation_id == conversation_id
                )
            )
        ).scalar_one()
        if current != expected_count:
            await session.rollback()
            raise ConversationChanged(f"expected {expected_count} messages, found {current}")

    for m in messages:
        row = Message(
            customer_id=customer_id,
            conversation_id=conversation_id,
            role=m["role"],
            content=_to_json(m["content"]),
        )
        session.add(row)

    await session.commit()


def _to_json(content) -> list[dict] | str:
    if isinstance(content, str):
        return content

    return [
        item.model_dump(mode="json", exclude_none=True) if hasattr(item, "model_dump") else item
        for item in content
    ]
