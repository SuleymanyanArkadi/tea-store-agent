"""POST /chat with two simultaneous messages in one conversation (the model is faked)."""

import asyncio

import httpx
import pytest
from anthropic.types import TextBlock
from sqlalchemy import delete, text

from app import main
from app.config import settings
from app.db import SessionLocal, engine
from app.main import app
from app.models import Message


def run(coro):
    async def wrapper():
        try:
            return await coro
        finally:
            await engine.dispose()

    return asyncio.run(wrapper())


@pytest.fixture(autouse=True)
def setup(monkeypatch):
    monkeypatch.setattr(settings, "api_key", "test-bot")

    async def slow_fake_answer(client, ctx, history):
        await asyncio.sleep(0.3)  # the "model is thinking"; the other request arrives meanwhile
        history.append({"role": "assistant", "content": [TextBlock(text="ok", type="text")]})
        return "ok"

    monkeypatch.setattr(main, "answer", slow_fake_answer)

    async def count():
        async with SessionLocal() as s:
            return (await s.execute(text("SELECT count(*) FROM messages"))).scalar_one()

    if run(count()) != 0:
        pytest.skip("messages table is not empty")
    yield

    async def clean():
        async with SessionLocal() as s:
            await s.execute(delete(Message))
            await s.commit()

    run(clean())


def _post(client, customer, conversation, message):
    return client.post(
        "/chat",
        headers={"X-API-Key": "test-bot"},
        json={"conversation_id": conversation, "customer_id": customer, "message": message},
    )


def test_two_simultaneous_messages_one_is_answered_the_other_gets_409():
    async def go():
        async with httpx.AsyncClient(
            transport=httpx.ASGITransport(app=app), base_url="http://t"
        ) as c:
            r1, r2 = await asyncio.gather(
                _post(c, "tg-100", "x", "first"), _post(c, "tg-100", "x", "second")
            )
        assert sorted([r1.status_code, r2.status_code]) == [200, 409]
        async with SessionLocal() as s:
            n = (await s.execute(text("SELECT count(*) FROM messages"))).scalar_one()
        assert n == 2  # one user message and one answer: the loser saved nothing

    run(go())


def test_different_conversations_do_not_block_each_other():
    async def go():
        async with httpx.AsyncClient(
            transport=httpx.ASGITransport(app=app), base_url="http://t"
        ) as c:
            r1, r2, r3 = await asyncio.gather(
                _post(c, "tg-100", "x", "a"),
                _post(c, "tg-100", "y", "b"),
                _post(c, "tg-200", "x", "c"),
            )
        assert [r1.status_code, r2.status_code, r3.status_code] == [200, 200, 200]

    run(go())


def test_sequential_messages_in_one_conversation_work():
    async def go():
        async with httpx.AsyncClient(
            transport=httpx.ASGITransport(app=app), base_url="http://t"
        ) as c:
            assert (await _post(c, "tg-100", "x", "one")).status_code == 200
            assert (await _post(c, "tg-100", "x", "two")).status_code == 200

    run(go())
