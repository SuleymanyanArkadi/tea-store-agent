"""Lesson 9, experiment: two workers take jobs from the same queue table.

Run:  uv run python -m lessons.lesson9_queue_race [naive|for-update|skip-locked]
(no argument = all three, one after another). No API calls, no cost.

The queue is a temporary table `exp_jobs`; it is dropped at the end.
Every worker does:  one transaction = pick a pending job -> "work" (0.2 s) -> mark it done.
We count how many times the work really ran for each job.
"""

import asyncio
import sys
import time
from collections import Counter

from sqlalchemy import text

from app.db import SessionLocal

JOBS = 10
LOCK_CLAUSE = {
    "naive": "",  # just read the first pending row
    "for-update": "FOR UPDATE",  # lock the row; others WAIT for it
    "skip-locked": "FOR UPDATE SKIP LOCKED",  # lock the row; others SKIP locked rows
}


async def worker(name: str, mode: str, executed: Counter, per_worker: Counter) -> None:
    while True:
        async with SessionLocal() as session:
            async with session.begin():
                row = (
                    await session.execute(
                        text(
                            "SELECT id FROM exp_jobs WHERE status = 'pending' "
                            f"ORDER BY id LIMIT 1 {LOCK_CLAUSE[mode]}"
                        )
                    )
                ).first()
                if row is None:
                    return  # nothing to do: this worker stops
                job_id = row[0]
                await asyncio.sleep(0.2)  # the "work" (parsing a document, sending a message...)
                executed[job_id] += 1
                per_worker[name] += 1
                await session.execute(
                    text("UPDATE exp_jobs SET status = 'done' WHERE id = :id"), {"id": job_id}
                )


async def run(mode: str) -> None:
    async with SessionLocal() as session:
        async with session.begin():
            await session.execute(text("DROP TABLE IF EXISTS exp_jobs"))
            await session.execute(
                text("CREATE TABLE exp_jobs (id int PRIMARY KEY, status text NOT NULL)")
            )
            for i in range(1, JOBS + 1):
                await session.execute(
                    text("INSERT INTO exp_jobs VALUES (:id, 'pending')"), {"id": i}
                )
    executed: Counter = Counter()
    per_worker: Counter = Counter()
    started = time.perf_counter()
    try:
        await asyncio.gather(
            worker("worker-A", mode, executed, per_worker),
            worker("worker-B", mode, executed, per_worker),
        )
        elapsed = time.perf_counter() - started
        async with SessionLocal() as session:
            left = (
                await session.execute(text("SELECT count(*) FROM exp_jobs WHERE status='pending'"))
            ).scalar_one()
    finally:
        async with SessionLocal() as session:
            async with session.begin():
                await session.execute(text("DROP TABLE IF EXISTS exp_jobs"))

    twice = sorted(j for j, n in executed.items() if n > 1)
    print(f"\n=== {mode}")
    print(f"work ran {sum(executed.values())} times for {JOBS} jobs")
    print(f"jobs done twice: {twice or 'none'}")
    print(f"jobs left unprocessed: {left}")
    print(f"per worker: {dict(per_worker)}")
    print(f"time: {elapsed:.1f} s  (one job = 0.2 s, ten jobs one after another = 2.0 s)")


async def main() -> None:
    modes = sys.argv[1:] or list(LOCK_CLAUSE)
    for mode in modes:
        await run(mode)


asyncio.run(main())
