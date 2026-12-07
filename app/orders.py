"""Lesson 4, part B: reading orders through a session.

TODO 2: write  async def get_order(session: AsyncSession, order_id: str) -> Order | None
using  await session.get(Order, order_id)  (look up by primary key).

TODO 3: write  async def count_by_status(session) -> dict[str, int]
using select(Order.status, func.count()).group_by(Order.status)  and  await session.execute(...).
"""
