from datetime import timedelta

from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.models import Job


async def enqueue(session: AsyncSession, type: str, payload: dict) -> int:
    job = Job(type=type, payload=payload)
    session.add(job)
    await session.flush()
    return job.id


async def claim_next(session: AsyncSession) -> Job | None:
    res = await session.execute(
        select(Job)
        .where(Job.status == "pending")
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
