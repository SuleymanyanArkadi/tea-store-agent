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


async def _cancel_locked(session: AsyncSession, order_id: str, customer_id: str) -> dict:
    """Cancel inside a transaction the CALLER has opened. Locks the order row first."""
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


async def cancel_order(session: AsyncSession, order_id: str, customer_id: str) -> dict:
    async with session.begin():
        return await _cancel_locked(session, order_id, customer_id)


async def check_cancellable(session: AsyncSession, order_id: str, customer_id: str) -> dict | None:
    """Read-only: None if the order can be cancelled now, otherwise the error to show."""
    order = await get_order(session, order_id, customer_id)
    if not order:
        return {"error": "order not found"}
    if order.status == "cancelled":
        return {"status": "already_cancelled"}
    if order.status != "processing":
        return {"error": f"cannot cancel: order is '{order.status}'"}
    return None
