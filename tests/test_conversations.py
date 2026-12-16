"""Several conversations per customer: start a new one, list them, switch (model is faked)."""

import asyncio

import httpx
import pytest
from anthropic.types import TextBlock
from sqlalchemy import delete, text

from app import main
from app.config import settings
from app.db import SessionLocal, engine
from app.main import app
from app.models import CustomerState, Message

KEY = {"X-API-Key": "test-bot"}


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
    monkeypatch.setattr(settings, "daily_message_limit", 0)

    async def fake_answer(client, ctx, history):
        await asyncio.sleep(0.2 if ctx.customer_id == "slow" else 0)
        history.append({"role": "assistant", "content": [TextBlock(text="ok", type="text")]})
        return "ok"

    monkeypatch.setattr(main, "answer", fake_answer)

    async def counts():
        async with SessionLocal() as s:
            q = "SELECT (SELECT count(*) FROM messages) + (SELECT count(*) FROM customer_state)"
            return (await s.execute(text(q))).scalar_one()

    if run(counts()) != 0:
        pytest.skip("messages or customer_state are not empty")
    yield

    async def clean():
        async with SessionLocal() as s:
            await s.execute(delete(Message))
            await s.execute(delete(CustomerState))
            await s.commit()

    run(clean())


def _client():
    return httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://t")


async def _chat(c, customer, message, conversation=None):
    body = {"customer_id": customer, "message": message}
    if conversation:
        body["conversation_id"] = conversation
    return await c.post("/chat", headers=KEY, json=body)


async def _list(c, customer) -> dict:
    return (await c.get("/conversations", params={"customer_id": customer}, headers=KEY)).json()


async def _count(conversation: str) -> int:
    async with SessionLocal() as s:
        q = text("SELECT count(*) FROM messages WHERE conversation_id = :c")
        return (await s.execute(q, {"c": conversation})).scalar_one()


def test_without_a_conversation_id_the_messages_go_to_one_active_conversation():
    async def go():
        async with _client() as c:
            await _chat(c, "tg-1", "first question")
            await _chat(c, "tg-1", "second question")
            data = await _list(c, "tg-1")
        assert len(data["items"]) == 1
        assert data["items"][0]["id"] == data["active"]
        assert data["items"][0]["title"] == "first question"
        assert data["items"][0]["turns"] == 2
        assert await _count(data["active"]) == 4  # 2 questions + 2 answers

    run(go())


def test_new_starts_an_empty_conversation_and_the_old_one_is_kept():
    async def go():
        async with _client() as c:
            await _chat(c, "tg-1", "about delivery")
            old = (await _list(c, "tg-1"))["active"]
            r = await c.post("/conversations", headers=KEY, json={"customer_id": "tg-1"})
            assert r.status_code == 201
            new = r.json()["id"]
            assert new != old
            data = await _list(c, "tg-1")  # the new one is empty, still shown first
            assert data["active"] == new
            assert data["items"][0] == {**data["items"][0], "id": new, "title": "New conversation"}
            await _chat(c, "tg-1", "about returns")
        assert await _count(new) == 2 and await _count(old) == 2  # nothing leaked between them

    run(go())


def test_switching_back_continues_the_old_conversation():
    async def go():
        async with _client() as c:
            await _chat(c, "tg-1", "about delivery")
            old = (await _list(c, "tg-1"))["active"]
            await c.post("/conversations", headers=KEY, json={"customer_id": "tg-1"})
            await _chat(c, "tg-1", "about returns")
            r = await c.put(
                "/conversations/active",
                headers=KEY,
                json={"customer_id": "tg-1", "conversation_id": old},
            )
            assert r.status_code == 200
            await _chat(c, "tg-1", "one more thing about delivery")
        assert await _count(old) == 4

    run(go())


def test_a_customer_cannot_switch_to_somebody_elses_conversation():
    async def go():
        async with _client() as c:
            await _chat(c, "tg-2", "private question")
            theirs = (await _list(c, "tg-2"))["active"]
            await _chat(c, "tg-1", "mine")
            mine = (await _list(c, "tg-1"))["active"]
            r = await c.put(
                "/conversations/active",
                headers=KEY,
                json={"customer_id": "tg-1", "conversation_id": theirs},
            )
            assert r.status_code == 404
            unknown = await c.put(
                "/conversations/active",
                headers=KEY,
                json={"customer_id": "tg-1", "conversation_id": "nope"},
            )
            assert unknown.status_code == 404
            assert (await _list(c, "tg-1"))["active"] == mine  # unchanged

    run(go())


def test_the_conversation_endpoints_need_the_api_key():
    async def go():
        async with _client() as c:
            assert (
                await c.get("/conversations", params={"customer_id": "tg-1"})
            ).status_code == 401
            assert (await c.post("/conversations", json={"customer_id": "tg-1"})).status_code == 401
            body = {"customer_id": "tg-1", "conversation_id": "x"}
            assert (await c.put("/conversations/active", json=body)).status_code == 401

    run(go())


def test_an_explicit_conversation_id_still_works_and_does_not_change_the_active_one():
    async def go():
        async with _client() as c:
            await _chat(c, "tg-1", "hello")
            active = (await _list(c, "tg-1"))["active"]
            await _chat(c, "tg-1", "from another channel", conversation="web-widget-7")
            assert (await _list(c, "tg-1"))["active"] == active
        assert await _count("web-widget-7") == 2

    run(go())


def test_the_first_two_messages_at_once_land_in_the_same_conversation():
    async def go():
        async with _client() as c:
            r = await asyncio.gather(_chat(c, "slow", "a"), _chat(c, "slow", "b"))
            data = await _list(c, "slow")
        assert len(data["items"]) == 1  # one conversation, not two
        assert sorted(x.status_code for x in r) == [200, 409]  # the usual same-conversation rule

    run(go())


def test_long_titles_are_shortened():
    async def go():
        async with _client() as c:
            await _chat(c, "tg-1", "word " * 40)
            title = (await _list(c, "tg-1"))["items"][0]["title"]
        assert len(title) <= 40 and title.endswith("…")

    run(go())
