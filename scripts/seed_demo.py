"""Create the demo orders, so a fresh database can show order status and cancellation.

Run:  uv run python -m scripts.seed_demo [customer_id]     (default customer: tg-100)
A Telegram customer id is "tg-<your Telegram user id>": pass yours to see these orders in
your own chat. Safe to run twice: existing orders are left alone.
"""

import asyncio
import sys
from datetime import date

from sqlalchemy.dialects.postgresql import insert

from app.db import SessionLocal
from app.models import Order


def demo_orders(customer: str) -> list[dict]:
    rows = [
        {
            "id": "T-1001",
            "customer_id": customer,
            "status": "delivered",
            "delivered_on": date(2026, 11, 28),
        },
        {
            "id": "T-1002",
            "customer_id": customer,
            "status": "shipped",
            "carrier": "DHL",
            "eta": date(2026, 12, 10),
        },
        {"id": "T-1004", "customer_id": customer, "status": "processing"},
        # Belongs to somebody else: shows that a customer cannot see foreign orders
        {"id": "T-1003", "customer_id": "tg-200", "status": "processing"},
    ]
    empty = {"carrier": None, "eta": None, "delivered_on": None}  # same keys in every row
    return [empty | row for row in rows]


async def main() -> None:
    customer = sys.argv[1] if len(sys.argv) > 1 else "tg-100"
    async with SessionLocal() as session:
        await session.execute(insert(Order).values(demo_orders(customer)).on_conflict_do_nothing())
        await session.commit()
    print(f"Demo orders T-1001, T-1002, T-1004 for {customer} (and T-1003 for tg-200)")


if __name__ == "__main__":
    asyncio.run(main())
