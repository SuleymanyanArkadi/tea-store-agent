"""Lesson 9: put 5 echo jobs into the queue (the 4th one is told to fail).

Run:  uv run python -m scripts.enqueue_demo
Then, in another terminal:  uv run python -m app.worker
Look at the result:  docker compose exec postgres psql -U tea -d tea -c \
  "select id, status, attempts, last_error from jobs order by id"
"""

import asyncio

from app.db import SessionLocal
from app.jobs import enqueue


async def main() -> None:
    async with SessionLocal() as session:
        for n in range(1, 6):
            payload = {"message": f"job number {n}", "fail": n == 4}
            job_id = await enqueue(session, "echo", payload)
            print(f"queued job {job_id}: {payload}")
        await session.commit()  # harmless if enqueue already committed


asyncio.run(main())
