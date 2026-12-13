"""POST /chat refuses a customer after the daily limit, before the model is called."""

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


calls = []


@pytest.fixture(autouse=True)
def setup(monkeypatch):
    monkeypatch.setattr(settings, "api_key", "test-bot")
    monkeypatch.setattr(settings, "daily_message_limit", 3)
    calls.clear()

    async def fake_answer(client, ctx, history):
        calls.append(ctx.customer_id)
        history.append({"role": "assistant", "content": [TextBlock(text="ok", type="text")]})
        return "ok"

    monkeypatch.setattr(main, "answer", fake_answer)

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


def _post(client, customer, message="hi", conversation="c"):
    return client.post(
        "/chat",
        headers={"X-API-Key": "test-bot"},
        json={"conversation_id": conversation, "customer_id": customer, "message": message},
    )


def _client():
    return httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://t")


def test_the_message_over_the_limit_gets_429_and_the_model_is_not_called():
    async def go():
        async with _client() as c:
            codes = [(await _post(c, "tg-100", f"m{i}")).status_code for i in range(4)]
        assert codes == [200, 200, 200, 429]
        assert len(calls) == 3  # the refused message cost nothing

    run(go())


def test_the_limit_is_per_customer_and_spans_conversations():
    async def go():
        async with _client() as c:
            for i in range(3):
                assert (await _post(c, "tg-100", "x", conversation=f"day-{i}")).status_code == 200
            assert (await _post(c, "tg-100", "x", conversation="another")).status_code == 429
            assert (await _post(c, "tg-200", "x")).status_code == 200  # someone else is fine

    run(go())


def test_yesterdays_messages_do_not_count():
    async def go():
        async with _client() as c:
            for i in range(3):
                assert (await _post(c, "tg-100", f"m{i}")).status_code == 200
            async with SessionLocal() as s:
                await s.execute(text("UPDATE messages SET created_at = now() - interval '2 days'"))
                await s.commit()
            assert (await _post(c, "tg-100", "again")).status_code == 200

    run(go())


def test_limit_zero_means_no_limit(monkeypatch):
    monkeypatch.setattr(settings, "daily_message_limit", 0)

    async def go():
        async with _client() as c:
            codes = [(await _post(c, "tg-100", f"m{i}")).status_code for i in range(5)]
        assert codes == [200] * 5

    run(go())


def test_tool_results_are_not_counted_as_customer_messages():
    async def go():
        async with SessionLocal() as s:
            for _ in range(5):  # a tool result is stored with role "user" too
                s.add(
                    Message(
                        customer_id="tg-100",
                        conversation_id="c",
                        role="user",
                        content=[{"type": "tool_result", "tool_use_id": "t", "content": "{}"}],
                    )
                )
            await s.commit()
        async with _client() as c:
            assert (await _post(c, "tg-100", "first real message")).status_code == 200

    run(go())
