"""Lesson 4, part B: reading orders through a session.

TODO 2: write  async def get_order(session: AsyncSession, order_id: str) -> Order | None
using  await session.get(Order, order_id)  (look up by primary key).

TODO 3: write  async def count_by_status(session) -> dict[str, int]
using select(Order.status, func.count()).group_by(Order.status)  and  await session.execute(...).
"""

from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.models import Order


async def get_order(session: AsyncSession, order_id: str, customer_id: str) -> Order | None:
    res = await session.execute(
        select(Order).where(Order.id == order_id, Order.customer_id == customer_id)
    )
    return res.scalar_one_or_none()


async def count_by_status(session: AsyncSession) -> dict[str, int]:
    result = await session.execute(select(Order.status, func.count()).group_by(Order.status))
    return {status: count for status, count in result.all()}
