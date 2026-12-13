from datetime import UTC, datetime, timedelta

from sqlalchemy import select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession

from app.jobs import enqueue
from app.history import save_messages
from app.models import Handoff, Message


async def create_handoff(
    session: AsyncSession, reason: str, customer_id: str, conversation_id: str
) -> dict:
    handoff = Handoff(
        reason=reason,
        customer_id=customer_id,
        conversation_id=conversation_id,
    )
    try:
        session.add(handoff)
        await session.flush()
        await enqueue(session, "notify_operator", {"handoff_id": handoff.id})
        await session.commit()
    except IntegrityError:
        # This means there's already an open handoff for this customer and conversation.
        await session.rollback()
        return {"status": "already_handed_over"}
    await session.refresh(handoff)
    return {"status": "handed_over"}


class HandoffNotOpen(Exception):
    """The handoff was already answered."""


async def get_open_handoff(session: AsyncSession, customer_id: str) -> Handoff | None:
    """The customer's open handoff, if any. While it is open, a human answers, not the agent."""
    result = await session.execute(
        select(Handoff).where(Handoff.customer_id == customer_id, Handoff.status == "open")
    )
    return result.scalar_one_or_none()


def is_expired(handoff: Handoff, hours: int) -> bool:
    """A forgotten handoff must not silence the agent for ever."""
    return handoff.created_at < datetime.now(UTC) - timedelta(hours=hours)


async def resolve_handoff(
    session: AsyncSession, handoff_id: int, new_status: str = "resolved"
) -> Handoff | None:
    """Close an open handoff so the customer can be handed over again later.

    Returns None if there is no such handoff. Raises HandoffNotOpen if it is already closed.
    FOR UPDATE: two operators answering at the same moment cannot both succeed.
    """
    result = await session.execute(
        select(Handoff).where(Handoff.id == handoff_id).with_for_update()
    )
    handoff = result.scalar_one_or_none()
    if handoff is None:
        return None
    if handoff.status != "open":
        await session.rollback()
        raise HandoffNotOpen(handoff_id)
    handoff.status = new_status
    await session.commit()
    return handoff


async def forward_customer_message(
    session: AsyncSession, handoff: Handoff, conversation_id: str, text: str
) -> None:
    """Human mode: keep the customer's message in the history and tell the operator.

    The message and the job are written by ONE commit: either both exist or neither.
    """
    session.add(
        Message(
            customer_id=handoff.customer_id,
            conversation_id=conversation_id,
            role="user",
            content=text,
        )
    )
    await enqueue(session, "forward_to_operator", {"handoff_id": handoff.id, "text": text})
    await session.commit()


async def add_operator_reply(session: AsyncSession, handoff_id: int, text: str) -> Handoff | None:
    """Keep what the human wrote in the conversation, so the agent knows it after /close."""
    handoff = await session.get(Handoff, handoff_id)
    if handoff is None:
        return None
    if handoff.status != "open":
        raise HandoffNotOpen(handoff_id)
    await save_messages(
        session,
        handoff.customer_id,
        handoff.conversation_id,
        [{"role": "assistant", "content": f"[Support team] {text}"}],
    )
    return handoff
