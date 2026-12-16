"""handoff + notify_operator job.

Run against the test database (see tests/conftest.py). Telegram is replaced by a fake: the
tests must never send real messages. They need `jobs` and `handoffs` to be empty and clean
both tables at the end.
"""

import asyncio

import pytest
from sqlalchemy import delete, select, text

from app.db import SessionLocal, engine
from app.handoffs import create_handoff
from app.models import Handoff, Job
from app.worker import handle_notify_operator


def run(coro):
    async def wrapper():
        try:
            return await coro
        finally:
            await engine.dispose()

    return asyncio.run(wrapper())


async def _counts() -> tuple[int, int]:
    async with SessionLocal() as s:
        jobs = (await s.execute(text("SELECT count(*) FROM jobs"))).scalar_one()
        handoffs = (await s.execute(text("SELECT count(*) FROM handoffs"))).scalar_one()
    return jobs, handoffs


@pytest.fixture(autouse=True)
def clean_tables():
    if run(_counts()) != (0, 0):
        pytest.skip("jobs or handoffs is not empty: refusing to touch real data")
    yield

    async def clean():
        async with SessionLocal() as s:
            await s.execute(delete(Job))
            await s.execute(delete(Handoff))
            await s.commit()

    run(clean())


async def _create(customer="tg-100", conversation="c1", reason="wants a human") -> dict:
    async with SessionLocal() as s:
        return await create_handoff(s, reason, customer, conversation)


async def _jobs() -> list[Job]:
    async with SessionLocal() as s:
        return list((await s.execute(select(Job).order_by(Job.id))).scalars())


async def _handoffs() -> list[Handoff]:
    async with SessionLocal() as s:
        return list((await s.execute(select(Handoff).order_by(Handoff.id))).scalars())


def test_handoff_and_its_job_are_created_together():
    async def go():
        assert await _create() == {"status": "handed_over"}
        [handoff] = await _handoffs()
        [job] = await _jobs()
        assert job.type == "notify_operator"
        assert job.status == "pending"
        assert job.payload == {"handoff_id": handoff.id}  # the id is real, not None

    run(go())


def test_duplicate_handoff_creates_no_second_job():
    async def go():
        await _create()
        assert await _create() == {"status": "already_handed_over"}
        assert len(await _handoffs()) == 1
        assert len(await _jobs()) == 1  # the failed attempt rolled back its job too

    run(go())


def test_notify_marks_the_handoff_and_a_repeat_does_not_notify_again(monkeypatch):
    sent = []

    async def fake_send(text: str, thread_id=None) -> None:
        sent.append(text)

    # The handler looks up `send_to_operator` in app.worker when it runs, so we replace it there.
    monkeypatch.setattr("app.worker.send_to_operator", fake_send)

    async def go():
        await _create(reason="wants a human")
        [job] = await _jobs()
        await handle_notify_operator(job.payload)
        await handle_notify_operator(job.payload)  # the same job runs twice
        assert len(sent) == 1
        assert "wants a human" in sent[0]
        [handoff] = await _handoffs()
        assert handoff.notified_at is not None

    run(go())


def test_failed_send_is_an_error_and_the_handoff_stays_unnotified(monkeypatch):
    async def broken_send(text: str, thread_id=None) -> None:
        raise RuntimeError("telegram down")

    monkeypatch.setattr("app.worker.send_to_operator", broken_send)

    async def go():
        await _create()
        [job] = await _jobs()
        with pytest.raises(RuntimeError, match="telegram down"):
            await handle_notify_operator(job.payload)  # the worker will retry this job
        [handoff] = await _handoffs()
        assert handoff.notified_at is None  # not marked: the message must not be lost

    run(go())


def test_notify_with_unknown_handoff_or_bad_payload_is_an_error():
    async def go():
        with pytest.raises(ValueError):
            await handle_notify_operator({})
        with pytest.raises(ValueError):
            await handle_notify_operator({"handoff_id": 999999})

    run(go())
