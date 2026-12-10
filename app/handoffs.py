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
