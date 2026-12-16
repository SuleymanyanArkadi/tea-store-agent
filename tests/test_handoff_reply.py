"""Operator answers a handoff: admin endpoints (real test DB) and the /reply handler (fakes)."""

import asyncio
from types import SimpleNamespace
from unittest.mock import AsyncMock

import httpx
import pytest
from aiogram.exceptions import TelegramForbiddenError
from sqlalchemy import delete, text

from app import bot
from app.config import settings
from app.db import SessionLocal, engine
from app.handoffs import create_handoff
from app.main import app
from app.models import Handoff, Job, Message

ADMIN = {"X-Admin-Key": "test-admin"}
OPERATOR = 777


def run(coro):
    async def wrapper():
        try:
            return await coro
        finally:
            await engine.dispose()

    return asyncio.run(wrapper())


@pytest.fixture(autouse=True)
def setup(monkeypatch):
    monkeypatch.setattr(settings, "admin_key", "test-admin")
    monkeypatch.setattr(settings, "operator_chat_id", OPERATOR)
    monkeypatch.setattr(settings, "api_url", "http://t")

    async def counts():
        async with SessionLocal() as s:
            return (await s.execute(text("SELECT count(*) FROM handoffs"))).scalar_one()

    if run(counts()) != 0:
        pytest.skip("handoffs table is not empty")  # also messages: see the cleanup below
    yield

    async def clean():
        async with SessionLocal() as s:
            await s.execute(delete(Job))
            await s.execute(delete(Handoff))
            await s.execute(delete(Message))
            await s.commit()

    run(clean())


async def _make(customer="tg-555", conversation="c1") -> int:
    async with SessionLocal() as s:
        await create_handoff(s, "wants a human", customer, conversation)
    async with SessionLocal() as s:
        return (await s.execute(text("SELECT max(id) FROM handoffs"))).scalar_one()


def _api():
    return httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://t")


# ---- the API -----------------------------------------------------------------------------


def test_handoff_endpoints_need_the_admin_key():
    async def go():
        hid = await _make()
        async with _api() as c:
            assert (await c.get(f"/handoffs/{hid}")).status_code == 401
            assert (await c.post(f"/handoffs/{hid}/resolve")).status_code == 401
            bot_key = {"X-API-Key": settings.api_key or "x"}  # the bot's own key is not enough
            assert (await c.get(f"/handoffs/{hid}", headers=bot_key)).status_code == 401

    run(go())


def test_get_and_resolve_a_handoff_once():
    async def go():
        hid = await _make()
        async with _api() as c:
            r = await c.get(f"/handoffs/{hid}", headers=ADMIN)
            assert r.json()["customer_id"] == "tg-555" and r.json()["status"] == "open"
            assert (await c.post(f"/handoffs/{hid}/resolve", headers=ADMIN)).status_code == 200
            assert (await c.post(f"/handoffs/{hid}/resolve", headers=ADMIN)).status_code == 409
            assert (await c.get("/handoffs/999999", headers=ADMIN)).status_code == 404

    run(go())


def test_after_resolving_the_customer_can_be_handed_over_again():
    async def go():
        hid = await _make()
        async with _api() as c:
            await c.post(f"/handoffs/{hid}/resolve", headers=ADMIN)
        async with SessionLocal() as s:
            result = await create_handoff(s, "again", "tg-555", "c1")
        assert result == {"status": "handed_over"}  # not "already_handed_over"

    run(go())


def test_two_simultaneous_resolves_only_one_wins(monkeypatch):
    # Make the race visible: the commit is slow, so the second request reads the row while the
    # first has not committed yet. Without FOR UPDATE both would see "open" and both would win.
    from sqlalchemy.ext.asyncio import AsyncSession

    real_commit = AsyncSession.commit

    async def slow_commit(self):
        await asyncio.sleep(0.3)
        await real_commit(self)

    monkeypatch.setattr(AsyncSession, "commit", slow_commit)

    async def go():
        hid = await _make()
        async with _api() as c:
            r = await asyncio.gather(
                c.post(f"/handoffs/{hid}/resolve", headers=ADMIN),
                c.post(f"/handoffs/{hid}/resolve", headers=ADMIN),
            )
        assert sorted(x.status_code for x in r) == [200, 409]

    run(go())


# ---- parsing and the bot handler ---------------------------------------------------------


@pytest.mark.parametrize(
    "text_, expected",
    [
        ("/reply 82 Hello there", (82, "Hello there")),
        ("/reply 7   spaces kept   inside", (7, "spaces kept   inside")),
        ("/reply", None),
        ("/reply 82", None),
        ("/reply abc hello", None),
        ("/reply 82    ", None),
    ],
)
def test_parse_reply(text_, expected):
    assert bot.parse_reply(text_) == expected


def _message(text_, user_id=OPERATOR):
    return SimpleNamespace(
        text=text_,
        from_user=SimpleNamespace(id=user_id),
        chat=SimpleNamespace(id=user_id, type="private"),  # a private chat id equals the user id
        message_thread_id=None,
        answer=AsyncMock(),
        bot=SimpleNamespace(send_message=AsyncMock()),
    )


def _call_handler(message):
    async def go():
        transport = httpx.ASGITransport(app=app)
        async with httpx.AsyncClient(transport=transport, base_url="http://t") as http:
            handler = bot.on_close if message.text.startswith("/close") else bot.on_reply
            await handler(message, http)

    run(go())


async def _status(hid: int) -> str:
    async with SessionLocal() as s:
        return (await s.execute(text(f"SELECT status FROM handoffs WHERE id={hid}"))).scalar_one()


async def _messages(customer: str) -> list[tuple[str, object]]:
    async with SessionLocal() as s:
        rows = await s.execute(
            text("SELECT role, content FROM messages WHERE customer_id=:c ORDER BY id"),
            {"c": customer},
        )
        return [(r.role, r.content) for r in rows]


def test_operator_reply_reaches_the_customer_and_the_handoff_stays_open():
    hid = run(_make("tg-555"))
    message = _message(f"/reply {hid} Your tea is on its way")
    _call_handler(message)
    message.bot.send_message.assert_awaited_once()
    chat, sent = message.bot.send_message.await_args.args
    assert chat == 555 and "Your tea is on its way" in sent
    assert run(_status(hid)) == "open"  # a conversation, not one answer
    # what the human wrote is kept, so the agent knows it later
    assert run(_messages("tg-555")) == [("assistant", "[Support team] Your tea is on its way")]


def test_a_stranger_gets_silence_and_nothing_is_sent():
    hid = run(_make())
    message = _message(f"/reply {hid} hacked", user_id=12345)
    _call_handler(message)
    message.bot.send_message.assert_not_awaited()
    message.answer.assert_not_awaited()  # not even "usage": no hint that the command exists


def test_the_operator_can_reply_many_times_until_the_handoff_is_closed():
    hid = run(_make())
    for text_ in ("one", "two"):
        message = _message(f"/reply {hid} {text_}")
        _call_handler(message)
        message.bot.send_message.assert_awaited_once()

    closing = _message(f"/close {hid}")
    _call_handler(closing)
    assert run(_status(hid)) == "resolved"
    closing.bot.send_message.assert_awaited_once()  # the customer is told the agent is back

    late = _message(f"/reply {hid} three")
    _call_handler(late)
    late.bot.send_message.assert_not_awaited()
    assert "already answered" in late.answer.await_args.args[0]


def test_close_is_for_the_operator_only_and_checks_its_input():
    hid = run(_make())
    stranger = _message(f"/close {hid}", user_id=12345)
    _call_handler(stranger)
    stranger.answer.assert_not_awaited()
    assert run(_status(hid)) == "open"

    for bad, expected in (
        ("/close", "Usage"),
        ("/close abc", "Usage"),
        ("/close 999999", "not found"),
    ):
        message = _message(bad)
        _call_handler(message)
        assert expected in message.answer.await_args.args[0]

    _call_handler(_message(f"/close {hid}"))
    again = _message(f"/close {hid}")
    _call_handler(again)
    assert "already closed" in again.answer.await_args.args[0]


def test_failed_delivery_keeps_the_handoff_open():
    hid = run(_make())
    message = _message(f"/reply {hid} hello")
    message.bot.send_message.side_effect = TelegramForbiddenError(
        method=None, message="bot was blocked by the user"
    )
    _call_handler(message)
    assert "stays open" in message.answer.await_args.args[0]

    async def status():
        async with SessionLocal() as s:
            return (
                await s.execute(text(f"SELECT status FROM handoffs WHERE id={hid}"))
            ).scalar_one()

    assert run(status()) == "open"


def test_unknown_handoff_and_bad_usage():
    message = _message("/reply 999999 hello")
    _call_handler(message)
    assert "not found" in message.answer.await_args.args[0]
    message = _message("/reply")
    _call_handler(message)
    assert "Usage" in message.answer.await_args.args[0]
