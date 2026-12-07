"""Run after your model and functions work:  uv run python lessons/lesson4_try_db.py"""

import asyncio

from app.db import SessionLocal
from app.orders import count_by_status, get_order


async def main() -> None:
    async with SessionLocal() as session:
        order = await get_order(session, "T-1002")
        print(order and (order.id, order.status, order.carrier, order.eta))
        print(await get_order(session, "T-9999"))
        print(await count_by_status(session))


asyncio.run(main())
