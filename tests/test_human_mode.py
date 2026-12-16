"""While a handoff is open the agent is silent: messages go to the operator (model is faked)."""

import asyncio

import httpx
import pytest
from anthropic.types import TextBlock
from sqlalchemy import delete, text

from app import main
from app.config import settings
from app.db import SessionLocal, engine
from app.handoffs import create_handoff
from app.main import HUMAN_MODE_ANSWER, app
from app.models import Handoff, Job, Message
from app.worker import handle_forward_to_operator

calls = []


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
    calls.clear()

    async def fake_answer(client, ctx, history):
        calls.append(ctx.customer_id)
        history.append({"role": "assistant", "content": [TextBlock(text="agent", type="text")]})
        return "agent"

    monkeypatch.setattr(main, "answer", fake_answer)

    async def counts():
        async with SessionLocal() as s:
            q = "SELECT (SELECT count(*) FROM handoffs) + (SELECT count(*) FROM messages)"
            return (await s.execute(text(q))).scalar_one()

    if run(counts()) != 0:
        pytest.skip("handoffs or messages are not empty")
    yield

    async def clean():
        async with SessionLocal() as s:
            await s.execute(delete(Job))
            await s.execute(delete(Handoff))
            await s.execute(delete(Message))
            await s.commit()

    run(clean())


def _client():
    return httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://t")


def _post(c, customer, message, conversation="c1"):
    return c.post(
        "/chat",
        headers={"X-API-Key": "test-bot"},
        json={"conversation_id": conversation, "customer_id": customer, "message": message},
    )


async def _handoff(customer="tg-100", conversation="c1") -> int:
    async with SessionLocal() as s:
        await create_handoff(s, "wants a human", customer, conversation)
    async with SessionLocal() as s:
        return (await s.execute(text("SELECT max(id) FROM handoffs"))).scalar_one()


async def _jobs(kind: str) -> list[Job]:
    async with SessionLocal() as s:
        rows = await s.execute(text(f"SELECT payload FROM jobs WHERE type='{kind}' ORDER BY id"))
        return [r.payload for r in rows]


def test_open_handoff_silences_the_agent_and_forwards_to_the_operator():
    async def go():
        hid = await _handoff()
        async with _client() as c:
            r = await _post(c, "tg-100", "Where is my refund?")
        assert r.json()["answer"] == HUMAN_MODE_ANSWER
        assert calls == []  # the model was not called
        assert {"handoff_id": hid, "text": "Where is my refund?"} in await _jobs(
            "forward_to_operator"
        )
        async with SessionLocal() as s:
            row = (await s.execute(text("SELECT role, content FROM messages"))).one()
        assert row.role == "user" and row.content == "Where is my refund?"

    run(go())


def test_the_silence_is_per_customer():
    async def go():
        await _handoff("tg-100")
        async with _client() as c:
            assert (await _post(c, "tg-200", "hi")).json()["answer"] == "agent"
        assert calls == ["tg-200"]

    run(go())


def test_it_lasts_over_conversations_and_ends_when_the_handoff_is_closed():
    async def go():
        hid = await _handoff("tg-100", "monday")
        async with _client() as c:
            r = await _post(c, "tg-100", "still waiting", conversation="tuesday")
            assert r.json()["answer"] == HUMAN_MODE_ANSWER  # a new day, still human mode
            await _close(hid)
            assert (await _post(c, "tg-100", "thanks", conversation="tuesday")).json()[
                "answer"
            ] == "agent"

    run(go())


async def _close(hid: int) -> None:
    async with SessionLocal() as s:
        await s.execute(text(f"UPDATE handoffs SET status='resolved' WHERE id={hid}"))
        await s.commit()


def test_a_forgotten_handoff_expires_and_the_agent_comes_back(monkeypatch):
    monkeypatch.setattr(settings, "human_mode_hours", 24)

    async def go():
        hid = await _handoff()
        async with SessionLocal() as s:
            await s.execute(
                text(f"UPDATE handoffs SET created_at = now() - interval '25 hours' WHERE id={hid}")
            )
            await s.commit()
        async with _client() as c:
            assert (await _post(c, "tg-100", "anyone?")).json()["answer"] == "agent"
        async with SessionLocal() as s:
            status = (
                await s.execute(text(f"SELECT status FROM handoffs WHERE id={hid}"))
            ).scalar_one()
        assert status == "expired"
        async with SessionLocal() as s:  # and the customer can be handed over again
            assert await create_handoff(s, "again", "tg-100", "c1") == {"status": "handed_over"}

    run(go())


def test_the_operator_sees_the_customers_message_with_the_commands(monkeypatch):
    sent = []

    async def fake_send(text_: str, thread_id=None) -> None:
        sent.append(text_)

    monkeypatch.setattr("app.worker.send_to_operator", fake_send)

    async def go():
        hid = await _handoff()
        await handle_forward_to_operator({"handoff_id": hid, "text": "Where is my refund?"})
        assert f"Handoff #{hid}" in sent[0] and "tg-100" in sent[0]
        assert "Where is my refund?" in sent[0]
        assert f"/reply {hid}" in sent[0] and f"/close {hid}" in sent[0]

    run(go())


def test_the_reply_endpoint_records_without_closing_and_needs_the_admin_key(monkeypatch):
    monkeypatch.setattr(settings, "admin_key", "test-admin")

    async def go():
        hid = await _handoff()
        async with _client() as c:
            body = {"text": "We refunded you"}
            assert (await c.post(f"/handoffs/{hid}/reply", json=body)).status_code == 401
            ok = await c.post(
                f"/handoffs/{hid}/reply", json=body, headers={"X-Admin-Key": "test-admin"}
            )
            assert ok.status_code == 200 and ok.json()["status"] == "open"
            await _close(hid)
            late = await c.post(
                f"/handoffs/{hid}/reply", json=body, headers={"X-Admin-Key": "test-admin"}
            )
            assert late.status_code == 409

    run(go())
