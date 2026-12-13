"""A customer can have many conversations and one of them is active.

The list is read from `messages` (it already stores conversation_id); the table
`customer_state` only remembers which one is active.
"""

import secrets

from sqlalchemy import text
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.ext.asyncio import AsyncSession

from app.models import CustomerState

LIST_LIMIT = 10
TITLE_LENGTH = 40


def new_conversation_id() -> str:
    return secrets.token_hex(4)  # 8 characters: short enough for Telegram button data


async def get_active(session: AsyncSession, customer_id: str) -> str:
    """The active conversation; the first call for a customer creates one.

    INSERT ... ON CONFLICT DO NOTHING: two first messages at the same moment end up with
    the same conversation instead of an error or two different ones.
    """
    await session.execute(
        insert(CustomerState)
        .values(customer_id=customer_id, active_conversation_id=new_conversation_id())
        .on_conflict_do_nothing(index_elements=["customer_id"])
    )
    state = await session.get(CustomerState, customer_id)
    await session.commit()
    return state.active_conversation_id


async def start_new(session: AsyncSession, customer_id: str) -> str:
    """Make a fresh, empty conversation the active one."""
    conversation_id = new_conversation_id()
    await _set_active(session, customer_id, conversation_id)
    return conversation_id


async def owns(session: AsyncSession, customer_id: str, conversation_id: str) -> bool:
    result = await session.execute(
        text(
            "SELECT 1 FROM messages WHERE customer_id = :c AND conversation_id = :v LIMIT 1"
        ),
        {"c": customer_id, "v": conversation_id},
    )
    return result.first() is not None


async def switch_to(session: AsyncSession, customer_id: str, conversation_id: str) -> bool:
    """Make an existing conversation of THIS customer the active one. False if it is not theirs."""
    if not await owns(session, customer_id, conversation_id):
        return False
    await _set_active(session, customer_id, conversation_id)
    return True


async def _set_active(session: AsyncSession, customer_id: str, conversation_id: str) -> None:
    statement = insert(CustomerState).values(
        customer_id=customer_id, active_conversation_id=conversation_id
    )
    await session.execute(
        statement.on_conflict_do_update(
            index_elements=["customer_id"],
            set_={"active_conversation_id": conversation_id, "updated_at": text("now()")},
        )
    )
    await session.commit()


async def list_conversations(session: AsyncSession, customer_id: str) -> dict:
    """The newest conversations first. The title is the customer's first message."""
    rows = await session.execute(
        text(
            """
            SELECT conversation_id,
                   count(*) FILTER (WHERE role = 'user'
                                    AND jsonb_typeof(content) = 'string') AS turns,
                   max(created_at) AS last_activity,
                   (array_agg(content #>> '{}' ORDER BY id)
                        FILTER (WHERE role = 'user' AND jsonb_typeof(content) = 'string'))[1]
                        AS title
            FROM messages
            WHERE customer_id = :c
            GROUP BY conversation_id
            ORDER BY max(created_at) DESC
            LIMIT :n
            """
        ),
        {"c": customer_id, "n": LIST_LIMIT},
    )
    items = [
        {
            "id": r.conversation_id,
            "title": _short(r.title or "(no text)"),
            "turns": r.turns,
            "last_activity": r.last_activity.isoformat(),
        }
        for r in rows
    ]
    active = await get_active(session, customer_id)
    if active not in {item["id"] for item in items}:
        # Just created with /new: no messages yet, so it is not in `messages`.
        items.insert(0, {"id": active, "title": "New conversation", "turns": 0, "last_activity": None})
    return {"active": active, "items": items}


def _short(title: str) -> str:
    title = " ".join(title.split())
    return title if len(title) <= TITLE_LENGTH else title[: TITLE_LENGTH - 1] + "…"
