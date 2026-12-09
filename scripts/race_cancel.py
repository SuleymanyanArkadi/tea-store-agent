"""Lesson 8: two cancel requests for the same order at the same moment.

Run:  uv run python -m scripts.race_cancel [--no-lock]

Default: the real cancel_order (with FOR UPDATE). Expected: one 'cancelled', one 'already_cancelled'.
--no-lock: a demo copy WITHOUT the lock, with a small pause between the check and the write
(the pause makes the race happen every time instead of once in a million).
The test order T-9001 is created and always deleted at the end.
"""

import asyncio
import sys

from sqlalchemy import delete, select

from app.db import SessionLocal
from app.models import Order
from app.orders import cancel_order

ORDER_ID, CUSTOMER = "T-9001", "tg-100"


async def cancel_without_lock(session, order_id, customer_id) -> dict:
    async with session.begin():
        result = await session.execute(
            select(Order).where(Order.id == order_id, Order.customer_id == customer_id)
        )  # no .with_for_update()
        order = result.scalar_one_or_none()
        if order.status != "processing":
            return {"status": "already_cancelled"}
        await asyncio.sleep(0.3)  # "the refund system is slow": the other request gets in here
        order.status = "cancelled"
        return {"status": "cancelled"}


async def one_request(func) -> dict:
    async with SessionLocal() as session:  # every request has its own session, like in the API
        return await func(session, ORDER_ID, CUSTOMER)


async def main() -> None:
    func = cancel_without_lock if "--no-lock" in sys.argv else cancel_order
    async with SessionLocal() as session:
        async with session.begin():
            await session.execute(delete(Order).where(Order.id == ORDER_ID))
            session.add(Order(id=ORDER_ID, customer_id=CUSTOMER, status="processing"))
    try:
        results = await asyncio.gather(one_request(func), one_request(func))
        print("results:", results)
        cancelled = [r for r in results if r.get("status") == "cancelled"]
        print("OK: exactly one real cancellation" if len(cancelled) == 1
              else f"BUG: {len(cancelled)} requests think they cancelled the order")
    finally:
        async with SessionLocal() as session:
            async with session.begin():
                await session.execute(delete(Order).where(Order.id == ORDER_ID))


asyncio.run(main())
