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


async def cancel_order(session: AsyncSession, order_id: str, customer_id: str) -> dict:
    async with session.begin():
        order = await session.execute(
            select(Order)
            .where(Order.id == order_id, Order.customer_id == customer_id)
            .with_for_update()
        )
        order = order.scalar_one_or_none()

        if not order:
            return {"error": "order not found"}
        elif order.status == "cancelled":
            return {"status": "already_cancelled"}
        elif order.status != "processing":
            return {"error": f"cannot cancel: order is '{order.status}'"}

        order.status = "cancelled"

        return {"status": "cancelled"}
