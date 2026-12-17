"""The operator group with Topics: one topic per handoff, answers by just writing, /close.

Telegram is faked everywhere: these tests never send a real message. They use the test
database and need `handoffs` and `jobs` to be empty (they clean up after themselves).
"""

import asyncio
from datetime import UTC, datetime
from types import SimpleNamespace
from typing import ClassVar
from unittest.mock import AsyncMock

import httpx
import pytest
from aiogram import Bot
from aiogram.exceptions import TelegramAPIError, TelegramBadRequest
from aiogram.types import Chat, Message, Update, User
from sqlalchemy import delete, select, text

from app import bot, worker
from app.config import settings
from app.db import SessionLocal, engine
from app.handoffs import create_handoff
from app.main import app
from app.models import Handoff, Job
from app.models import Message as DbMessage

GROUP = -1001234567890
ADMIN = {"X-Admin-Key": "test-admin"}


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
    monkeypatch.setattr(settings, "operator_chat_id", GROUP)
    monkeypatch.setattr(settings, "telegram_bot_token", "123456:TEST")
    monkeypatch.setattr(settings, "api_url", "http://t")

    async def counts():
        async with SessionLocal() as s:
            h = (await s.execute(text("SELECT count(*) FROM handoffs"))).scalar_one()
            j = (await s.execute(text("SELECT count(*) FROM jobs"))).scalar_one()
            return h, j

    if run(counts()) != (0, 0):
        pytest.skip("handoffs or jobs is not empty: refusing to touch real data")
    yield

    async def clean():
        async with SessionLocal() as s:
            await s.execute(delete(Job))
            await s.execute(delete(Handoff))
            await s.execute(delete(DbMessage))
            await s.commit()

    run(clean())


async def _make(customer="tg-555") -> int:
    async with SessionLocal() as s:
        await create_handoff(s, "wants a human", customer, "c1")
    async with SessionLocal() as s:
        return (await s.execute(text("SELECT max(id) FROM handoffs"))).scalar_one()


async def _set_thread(hid: int, thread_id: int) -> None:
    async with SessionLocal() as s:
        h = await s.get(Handoff, hid)
        h.operator_thread_id = thread_id
        await s.commit()


async def _handoff(hid: int) -> Handoff:
    async with SessionLocal() as s:
        return (await s.execute(select(Handoff).where(Handoff.id == hid))).scalar_one()


# ---- the worker: topic per handoff ---------------------------------------------------------


def test_a_handoff_in_a_topic_group_gets_its_own_topic_and_the_message_goes_there(monkeypatch):
    sent = []

    async def fake_send(text_, thread_id=None):
        sent.append((text_, thread_id))

    async def fake_open(handoff):
        return 77

    monkeypatch.setattr(worker, "send_to_operator", fake_send)
    monkeypatch.setattr(worker, "open_operator_topic", fake_open)

    async def go():
        hid = await _make()
        await worker.handle_notify_operator({"handoff_id": hid})
        [(message, thread)] = sent
        assert thread == 77
        assert "Write your answer here" in message and "/reply" not in message
        assert (await _handoff(hid)).operator_thread_id == 77

    run(go())


def test_a_retry_after_a_failed_send_reuses_the_topic(monkeypatch):
    opened = []
    attempts = []

    async def fake_open(handoff):
        opened.append(handoff.id)
        return 88

    async def flaky_send(text_, thread_id=None):
        attempts.append(thread_id)
        if len(attempts) == 1:
            raise RuntimeError("telegram down")

    monkeypatch.setattr(worker, "send_to_operator", flaky_send)
    monkeypatch.setattr(worker, "open_operator_topic", fake_open)

    async def go():
        hid = await _make()
        with pytest.raises(RuntimeError):
            await worker.handle_notify_operator({"handoff_id": hid})
        await worker.handle_notify_operator({"handoff_id": hid})  # the worker retries the job
        assert opened == [hid]  # one topic, not two
        assert attempts == [88, 88]

    run(go())


def test_the_customers_next_message_goes_into_the_same_topic(monkeypatch):
    sent = []

    async def fake_send(text_, thread_id=None):
        sent.append((text_, thread_id))

    monkeypatch.setattr(worker, "send_to_operator", fake_send)

    async def go():
        hid = await _make()
        await _set_thread(hid, 99)
        await worker.handle_forward_to_operator({"handoff_id": hid, "text": "Any news?"})
        [(message, thread)] = sent
        assert thread == 99 and "Any news?" in message and "/reply" not in message

    run(go())


def test_an_old_handoff_without_a_topic_gets_one_at_the_customers_next_message(monkeypatch):
    sent = []

    async def fake_send(text_, thread_id=None):
        sent.append(thread_id)

    async def fake_open(handoff):
        return 66

    monkeypatch.setattr(worker, "send_to_operator", fake_send)
    monkeypatch.setattr(worker, "open_operator_topic", fake_open)

    async def go():
        hid = await _make()  # no topic yet: it was opened before the group had Topics
        await worker.handle_forward_to_operator({"handoff_id": hid, "text": "Hello?"})
        assert sent == [66]
        assert (await _handoff(hid)).operator_thread_id == 66

    run(go())


class FakeBot:
    """Stands in for aiogram's Bot in the worker: records calls, can be made to fail."""

    forum = True
    fail_create = False
    created: ClassVar[list] = []

    def __init__(self, token):
        pass

    async def __aenter__(self):
        return self

    async def __aexit__(self, *args):
        return None

    async def get_chat(self, chat_id):
        return SimpleNamespace(is_forum=self.forum)

    async def create_forum_topic(self, chat_id, name, icon_custom_emoji_id=None):
        if self.fail_create:
            raise TelegramAPIError(method=None, message="not enough rights")
        FakeBot.created.append((chat_id, name, icon_custom_emoji_id))
        return SimpleNamespace(message_thread_id=321)


@pytest.fixture
def fake_bot(monkeypatch):
    FakeBot.forum, FakeBot.fail_create, FakeBot.created = True, False, []
    monkeypatch.setattr(worker, "Bot", FakeBot)
    return FakeBot


def _handoff_obj():
    return SimpleNamespace(id=82, customer_id="tg-100")


def test_open_topic_names_it_after_the_handoff_and_the_customer(fake_bot):
    assert run(worker.open_operator_topic(_handoff_obj())) == 321
    assert fake_bot.created == [(GROUP, "#82 tg-100", "5312241539987020022")]  # open = fire icon


def test_no_topic_when_the_chat_is_private_or_has_no_topics_or_rights_are_missing(
    fake_bot, monkeypatch
):
    fake_bot.forum = False
    assert run(worker.open_operator_topic(_handoff_obj())) is None  # a group without Topics
    fake_bot.forum, fake_bot.fail_create = True, True
    assert run(worker.open_operator_topic(_handoff_obj())) is None  # the bot may not create them
    monkeypatch.setattr(settings, "operator_chat_id", 777)  # a private chat: never asks Telegram
    fake_bot.fail_create = False
    assert run(worker.open_operator_topic(_handoff_obj())) is None
    assert fake_bot.created == []


def test_a_deleted_topic_does_not_lose_the_message(monkeypatch):
    calls = []

    class Bot_:
        def __init__(self, token):
            pass

        async def __aenter__(self):
            return self

        async def __aexit__(self, *args):
            return None

        async def send_message(self, chat_id, text_, message_thread_id=None):
            calls.append(message_thread_id)
            if message_thread_id is not None:
                raise TelegramBadRequest(method=None, message="message thread not found")

    monkeypatch.setattr(worker, "Bot", Bot_)
    run(worker.send_to_operator("hello", thread_id=5))
    assert calls == [5, None]  # tried the topic, then the main chat


# ---- the API: topic -> handoff -------------------------------------------------------------


def _api():
    return httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://t")


def test_by_thread_finds_the_open_handoff_only_and_needs_the_admin_key():
    async def go():
        hid = await _make()
        await _set_thread(hid, 41)
        async with _api() as c:
            assert (await c.get("/handoffs/by-thread/41")).status_code == 401
            found = await c.get("/handoffs/by-thread/41", headers=ADMIN)
            assert found.status_code == 200 and found.json()["id"] == hid
            assert (await c.get("/handoffs/by-thread/42", headers=ADMIN)).status_code == 404
            await c.post(f"/handoffs/{hid}/resolve", headers=ADMIN)
            assert (await c.get("/handoffs/by-thread/41", headers=ADMIN)).status_code == 404

    run(go())


# ---- the bot handlers ----------------------------------------------------------------------


def _msg(text_, chat_id=GROUP, thread=None, user_id=5):
    return SimpleNamespace(
        text=text_,
        from_user=SimpleNamespace(id=user_id),
        chat=SimpleNamespace(id=chat_id, type="supergroup"),
        message_thread_id=thread,
        answer=AsyncMock(),
        bot=SimpleNamespace(
            send_message=AsyncMock(), edit_forum_topic=AsyncMock(), close_forum_topic=AsyncMock()
        ),
    )


def _call(handler, message):
    async def go():
        transport = httpx.ASGITransport(app=app)
        async with httpx.AsyncClient(transport=transport, base_url="http://t") as http:
            await handler(message, http)

    run(go())


def test_writing_in_a_topic_answers_the_customer():
    hid = run(_make("tg-555"))
    run(_set_thread(hid, 41))
    message = _msg("Your tea is on its way", thread=41)
    _call(bot.on_operator_topic_text, message)
    chat, sent = message.bot.send_message.await_args.args
    assert chat == 555 and "Your tea is on its way" in sent
    assert "stays open" not in message.answer.await_args.args[0]  # short confirmation in a topic


def test_a_topic_without_an_open_handoff_sends_nothing():
    message = _msg("hello?", thread=999)
    _call(bot.on_operator_topic_text, message)
    message.bot.send_message.assert_not_awaited()
    assert "no open handoff" in message.answer.await_args.args[0]


def test_close_without_a_number_closes_this_topics_handoff_and_the_topic():
    hid = run(_make("tg-555"))
    run(_set_thread(hid, 41))
    message = _msg("/close", thread=41)
    _call(bot.on_close, message)
    assert run(_handoff(hid)).status == "resolved"
    message.bot.edit_forum_topic.assert_awaited_once()
    assert message.bot.edit_forum_topic.await_args.kwargs["name"].startswith("✅ #")
    message.bot.close_forum_topic.assert_awaited_once_with(GROUP, 41)


def test_close_without_a_number_outside_a_topic_shows_the_usage():
    message = _msg("/close", thread=None)
    _call(bot.on_close, message)
    assert "Usage" in message.answer.await_args.args[0]


def test_other_chats_are_not_the_operator_chat():
    hid = run(_make("tg-555"))
    run(_set_thread(hid, 41))
    outsider = _msg("sneaky", chat_id=-100999, thread=41)
    assert not bot.in_operator_topic(outsider)
    _call(bot.on_close, _msg("/close", chat_id=-100999, thread=41))
    assert run(_handoff(hid)).status == "open"
    assert bot.in_operator_topic(_msg("answer", thread=41))
    assert not bot.in_operator_topic(_msg("main chat message", thread=None))


def test_chatid_tells_the_chat_id():
    message = _msg("/chatid")
    _call(lambda m, http: bot.on_chatid(m), message)
    assert str(GROUP) in message.answer.await_args.args[0]


# ---- routing: the group must never be treated as a customer --------------------------------


def _update(chat_id, chat_type, text_, user_id=5):
    message = Message(
        message_id=1,
        date=datetime.now(UTC),
        chat=Chat(id=chat_id, type=chat_type),
        from_user=User(id=user_id, is_bot=False, first_name="x"),
        text=text_,
    )
    return Update(update_id=1, message=message)


def _feed(update):
    """Run a real update through the dispatcher; return (Telegram calls, API calls)."""
    api_calls = []

    def api(request):
        api_calls.append(request.url.path)
        return httpx.Response(200, json={"answer": "ok", "actions": []})

    async def go():
        fake_bot = Bot("123456:TEST")
        fake_bot.session.make_request = AsyncMock(return_value=True)
        async with httpx.AsyncClient(transport=httpx.MockTransport(api)) as http:
            await bot.dp.feed_update(fake_bot, update, http=http)
        await fake_bot.session.close()
        return fake_bot.session.make_request.await_count

    return asyncio.run(go()), api_calls


def test_a_group_message_from_a_stranger_chat_never_reaches_the_agent():
    telegram_calls, api_calls = _feed(_update(-100999, "supergroup", "Where is my order?"))
    assert (telegram_calls, api_calls) == (0, [])


def test_a_message_in_the_operator_group_main_chat_never_reaches_the_agent():
    telegram_calls, api_calls = _feed(_update(GROUP, "supergroup", "hello team"))
    assert (telegram_calls, api_calls) == (0, [])


def test_a_private_message_still_reaches_the_agent():
    _, api_calls = _feed(_update(42, "private", "Where is my order?", user_id=42))
    assert api_calls == ["/chat"]


def test_a_human_reply_has_a_header_and_the_operators_text_cannot_break_the_message():
    from app.operator import support_message

    shown = support_message("Tea <b>&</b> more", "Leaf & Cup")
    assert shown.startswith("\U0001f4ac <b>Leaf &amp; Cup support</b>")
    assert "Tea &lt;b&gt;&amp;&lt;/b&gt; more" in shown  # typed tags are shown, not obeyed


def test_the_reply_is_sent_as_html_and_closing_shows_the_quick_buttons():
    hid = run(_make("tg-555"))
    run(_set_thread(hid, 41))
    reply = _msg("Your tea is on its way", thread=41)
    _call(bot.on_operator_topic_text, reply)
    assert reply.bot.send_message.await_args.kwargs["parse_mode"] == "HTML"
    closing = _msg("/close", thread=41)
    _call(bot.on_close, closing)
    kwargs = closing.bot.send_message.await_args.kwargs
    assert kwargs["reply_markup"] is not None  # the customer gets the buttons back


def test_a_refused_icon_does_not_stop_the_topic_from_being_closed():
    hid = run(_make("tg-555"))
    run(_set_thread(hid, 41))
    message = _msg("/close", thread=41)
    refused = TelegramBadRequest(method=None, message="DOCUMENT_INVALID")
    message.bot.edit_forum_topic = AsyncMock(side_effect=[refused, None])
    _call(bot.on_close, message)
    assert message.bot.edit_forum_topic.await_count == 2  # second try: the name only
    message.bot.close_forum_topic.assert_awaited_once_with(GROUP, 41)
