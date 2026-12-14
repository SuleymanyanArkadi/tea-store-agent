import random
from datetime import timedelta

from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.models import Job


BACKOFF_BASE = 5  # seconds before the 2nd attempt
BACKOFF_FACTOR = 4  # every next wait is 4 times longer: 5 s, 20 s, 80 s, ...
BACKOFF_MAX = 300  # but never longer than 5 minutes


def backoff_seconds(attempts: int, jitter: float = 0.2) -> float:
    """How long to wait before the next try, after `attempts` failed tries.

    Waits grow so that a service that is down (Telegram, the model API) is not hit again
    at once, and a random +-20% spread keeps many failed jobs from retrying in the same second.
    """
    delay = min(BACKOFF_BASE * BACKOFF_FACTOR ** max(attempts - 1, 0), BACKOFF_MAX)
    return delay * random.uniform(1 - jitter, 1 + jitter)


async def enqueue(session: AsyncSession, type: str, payload: dict) -> int:
    job = Job(type=type, payload=payload)
    session.add(job)
    await session.flush()
    return job.id


async def claim_next(session: AsyncSession) -> Job | None:
    res = await session.execute(
        select(Job)
        .where(Job.status == "pending", Job.run_after <= func.now())
        .order_by(Job.id)
        .limit(1)
        .with_for_update(skip_locked=True)
    )
    job = res.scalar_one_or_none()
    if job:
        job.status = "running"
        job.started_at = func.now()
        job.attempts += 1

        await session.commit()
        return job


async def mark_done(session: AsyncSession, job_id: int) -> None:
    job = await session.get(Job, job_id)
    if job:
        job.status = "done"
        await session.commit()


async def mark_failed(session: AsyncSession, job_id: int, error_message: str) -> None:
    job = await session.get(Job, job_id)
    if job:
        job.status = "failed"
        job.last_error = error_message
        if job.attempts < job.max_attempts:
            job.status = "pending"
            job.run_after = func.now() + timedelta(seconds=backoff_seconds(job.attempts))
        await session.commit()


async def requeue_stuck(session: AsyncSession, timeout_seconds: int) -> int:
    """Requeue jobs that have been running for longer than `timeout_seconds`."""
    cutoff = func.now() - timedelta(seconds=timeout_seconds)
    jobs = await session.execute(
        select(Job).where(Job.status == "running", Job.started_at < cutoff)
    )
    count = 0
    for job in jobs.scalars():
        if job.attempts < job.max_attempts:
            job.status = "pending"
            job.started_at = None
            count += 1
        else:
            job.status = "failed"
            job.last_error = "max attempts reached"

    await session.commit()
    return count
