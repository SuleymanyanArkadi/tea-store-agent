"""Tests for the job queue. They use the REAL database (the SKIP LOCKED behaviour cannot be faked).

The `jobs` table must be empty when the tests start (otherwise they skip, so we never touch
real jobs). Every test cleans the table at the end.
"""

import asyncio

import pytest
from sqlalchemy import delete, select, text

from app.db import SessionLocal, engine
from app.jobs import claim_next, mark_done, mark_failed, requeue_stuck
from app.jobs import enqueue as _enqueue
from app.models import Job


async def enqueue(session, type, payload) -> int:
    """enqueue() no longer commits (the caller does), so tests commit here."""
    job_id = await _enqueue(session, type, payload)
    await session.commit()
    return job_id


def run(coro):
    # one event loop per call: drop pooled connections that belong to a closed loop
    async def wrapper():
        try:
            return await coro
        finally:
            await engine.dispose()

    return asyncio.run(wrapper())


async def _count() -> int:
    async with SessionLocal() as s:
        return (await s.execute(text("SELECT count(*) FROM jobs"))).scalar_one()


@pytest.fixture(autouse=True)
def empty_jobs_table():
    if run(_count()) != 0:
        pytest.skip("jobs table is not empty: refusing to touch real jobs")
    yield

    async def clean():
        async with SessionLocal() as s:
            await s.execute(delete(Job))
            await s.commit()

    run(clean())


async def _make_due(job_id: int) -> None:
    """Pretend the backoff wait is over (instead of sleeping in a test)."""
    async with SessionLocal() as s:
        await s.execute(
            text("UPDATE jobs SET run_after = now() - interval '1 second' WHERE id = :id"),
            {"id": job_id},
        )
        await s.commit()


async def _get(job_id: int) -> Job:
    async with SessionLocal() as s:
        return (await s.execute(select(Job).where(Job.id == job_id))).scalar_one()


def test_enqueue_creates_a_pending_job():
    async def go():
        async with SessionLocal() as s:
            job_id = await enqueue(s, "echo", {"x": 1})
        job = await _get(job_id)
        assert (job.status, job.attempts, job.payload) == ("pending", 0, {"x": 1})

    run(go())


def test_claim_marks_running_and_counts_the_attempt():
    async def go():
        async with SessionLocal() as s:
            job_id = await enqueue(s, "echo", {})
        async with SessionLocal() as s:
            job = await claim_next(s)
        assert job.id == job_id
        stored = await _get(job_id)
        assert (stored.status, stored.attempts) == ("running", 1)
        assert stored.started_at is not None

    run(go())


def test_claim_on_empty_queue_returns_none():
    async def go():
        async with SessionLocal() as s:
            assert await claim_next(s) is None

    run(go())


def test_jobs_are_taken_in_order_and_never_twice():
    async def go():
        async with SessionLocal() as s:
            ids = [await enqueue(s, "echo", {"n": n}) for n in range(5)]

        async def take():
            async with SessionLocal() as s:
                return await claim_next(s)

        taken = await asyncio.gather(*[take() for _ in range(5)])
        got = sorted(j.id for j in taken if j)
        assert got == ids  # five workers at once: each job exactly once, none lost

    run(go())


def test_done_job_is_not_claimed_again():
    async def go():
        async with SessionLocal() as s:
            job_id = await enqueue(s, "echo", {})
        async with SessionLocal() as s:
            await claim_next(s)
            await mark_done(s, job_id)
        async with SessionLocal() as s:
            assert await claim_next(s) is None
        assert (await _get(job_id)).status == "done"

    run(go())


def test_failed_job_is_retried_until_max_attempts_then_failed():
    async def go():
        async with SessionLocal() as s:
            job_id = await enqueue(s, "echo", {})
        for attempt in (1, 2, 3):
            await _make_due(job_id)
            async with SessionLocal() as s:
                job = await claim_next(s)
                assert job is not None and job.attempts == attempt
                await mark_failed(s, job_id, f"boom {attempt}")
        stored = await _get(job_id)
        assert (stored.status, stored.attempts, stored.last_error) == ("failed", 3, "boom 3")
        async with SessionLocal() as s:
            assert await claim_next(s) is None

    run(go())


def test_requeue_stuck_returns_old_running_jobs_to_pending():
    async def go():
        async with SessionLocal() as s:
            job_id = await enqueue(s, "echo", {})
            await claim_next(s)
        async with SessionLocal() as s:  # not stuck yet
            assert await requeue_stuck(s, timeout_seconds=60) == 0
        async with SessionLocal() as s:  # pretend the worker died 10 minutes ago
            await s.execute(
                text("UPDATE jobs SET started_at = now() - interval '10 minutes' WHERE id = :i"),
                {"i": job_id},
            )
            await s.commit()
        async with SessionLocal() as s:
            assert await requeue_stuck(s, timeout_seconds=60) == 1
        assert (await _get(job_id)).status == "pending"

    run(go())


def test_stuck_job_with_no_attempts_left_becomes_failed_not_pending():
    async def go():
        async with SessionLocal() as s:
            job_id = await enqueue(s, "echo", {})
            await s.execute(
                text(
                    "UPDATE jobs SET status='running', attempts=3, "
                    "started_at = now() - interval '10 minutes' WHERE id = :i"
                ),
                {"i": job_id},
            )
            await s.commit()
        async with SessionLocal() as s:
            assert await requeue_stuck(s, timeout_seconds=60) == 0
        stored = await _get(job_id)
        assert stored.status == "failed" and stored.last_error

    run(go())


# ---- backoff: a failed job waits before the next try ----------------------------------


def test_backoff_grows_and_has_a_ceiling():
    from app.jobs import BACKOFF_MAX, backoff_seconds

    waits = [backoff_seconds(n, jitter=0) for n in (1, 2, 3, 4, 5, 10)]
    assert waits[:3] == [5, 20, 80]
    assert waits == sorted(waits)
    assert waits[-1] == BACKOFF_MAX


def test_backoff_has_a_random_spread_within_twenty_percent():
    from app.jobs import backoff_seconds

    samples = [backoff_seconds(2) for _ in range(200)]
    assert all(16 <= x <= 24 for x in samples)  # 20 s +-20%
    assert len({round(x, 3) for x in samples}) > 100  # really random, not constant


def test_a_failed_job_is_not_claimed_again_until_its_wait_is_over():
    async def go():
        async with SessionLocal() as s:
            job_id = await enqueue(s, "echo", {})
        async with SessionLocal() as s:
            await claim_next(s)
            await mark_failed(s, job_id, "boom")
        stored = await _get(job_id)
        assert stored.status == "pending" and stored.attempts == 1
        async with SessionLocal() as s:
            assert await claim_next(s) is None  # still waiting
        await _make_due(job_id)
        async with SessionLocal() as s:
            job = await claim_next(s)
            assert job is not None and job.id == job_id

    run(go())


def test_each_failure_waits_longer_than_the_one_before():
    async def go():
        async with SessionLocal() as s:
            job_id = await enqueue(s, "echo", {})
        waits = []
        for _ in (1, 2):
            await _make_due(job_id)
            async with SessionLocal() as s:
                await claim_next(s)
                await mark_failed(s, job_id, "boom")
            async with SessionLocal() as s:
                waits.append(
                    (
                        await s.execute(
                            text(
                                "SELECT extract(epoch FROM run_after - now()) FROM jobs WHERE id = :i"
                            ),
                            {"i": job_id},
                        )
                    ).scalar_one()
                )
        assert 3 < waits[0] < 7  # about 5 s
        assert 14 < waits[1] < 26  # about 20 s

    run(go())


def test_a_waiting_job_does_not_block_the_jobs_behind_it():
    async def go():
        async with SessionLocal() as s:
            first = await enqueue(s, "echo", {"n": 1})
            second = await enqueue(s, "echo", {"n": 2})
        async with SessionLocal() as s:
            await claim_next(s)
            await mark_failed(s, first, "boom")  # now waits
        async with SessionLocal() as s:
            job = await claim_next(s)
            assert job is not None and job.id == second

    run(go())
