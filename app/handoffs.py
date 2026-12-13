from sqlalchemy import select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession

from app.jobs import enqueue
from app.models import Handoff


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


async def resolve_handoff(session: AsyncSession, handoff_id: int) -> Handoff | None:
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
    handoff.status = "resolved"
    await session.commit()
    return handoff
