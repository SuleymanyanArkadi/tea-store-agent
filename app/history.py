import json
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
        history.append({"role": m.role, "content": _without_thinking(m.content)})

    return history


def _without_thinking(content):
    """Drop the model's "thinking" blocks from an OLD answer.

    A thinking block is signed together with the system prompt it was written under. Our
    system prompt contains today's date, so after midnight the API refuses the old block
    ("signature ... bound to a different conversation"). The model does not need its old
    thoughts: its answers and tool results stay in the history. Blocks of the request that is
    running now are not affected: they are never loaded from the database.
    """
    if not isinstance(content, list):
        return content
    kept = [b for b in content if not (isinstance(b, dict) and "thinking" in b.get("type", ""))]
    return kept or content


TRIM_STEP = 10  # the start of the window moves in jumps of this many messages


def _is_typed_text(message: dict) -> bool:
    """A message the customer typed (not a tool result, which is also role 'user')."""
    return message["role"] == "user" and isinstance(message["content"], str)


def trim_history(history: list[dict], max_chars: int, step: int = TRIM_STEP) -> list[dict]:
    """Give the model only the END of a long conversation. The database keeps everything.

    Two rules decide how it is cut:
    1. The window must start with a message the customer typed. A tool_result without
       the tool_use before it (or an assistant turn first) is an error for the API.
    2. The start moves only in jumps of `step` messages (0, 10, 20, ...), and only when
       the rest no longer fits. Between jumps the start is the same for every request,
       so the beginning of the prompt stays identical and the prompt cache keeps working.
       Cutting "the last N" on every request would change the beginning each time.

    max_chars <= 0 turns trimming off. The newest customer message is always kept.
    """
    if max_chars <= 0 or not history:
        return history
    sizes = [len(json.dumps(m["content"], default=str)) for m in history]
    last_typed = max((i for i, m in enumerate(history) if _is_typed_text(m)), default=0)

    start = 0
    remaining = sum(sizes)
    while remaining > max_chars and start + step <= last_typed:
        remaining -= sum(sizes[start : start + step])
        start += step
    while start < last_typed and not _is_typed_text(history[start]):
        start += 1
    return history[start:]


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
