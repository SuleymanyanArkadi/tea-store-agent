"""Trimming the history the model sees. The database must keep everything."""

import asyncio
from itertools import pairwise

import httpx
import pytest
from sqlalchemy import delete, func, select

from app import main
from app.config import settings
from app.db import SessionLocal, engine
from app.history import trim_history
from app.main import app
from app.models import CustomerState, Message


def turn(i: int, size: int = 100) -> list[dict]:
    """One customer turn with a tool call, like a real one: 4 messages."""
    return [
        {"role": "user", "content": f"question {i}"},
        {
            "role": "assistant",
            "content": [{"type": "tool_use", "id": f"t{i}", "name": "x", "input": {}}],
        },
        {
            "role": "user",
            "content": [{"type": "tool_result", "tool_use_id": f"t{i}", "content": "r" * size}],
        },
        {"role": "assistant", "content": f"answer {i}"},
    ]


def conversation(turns: int, size: int = 100) -> list[dict]:
    return [m for i in range(turns) for m in turn(i, size)]


def test_a_short_conversation_is_untouched():
    history = conversation(3)
    assert trim_history(history, max_chars=100_000) == history


def test_trimming_can_be_switched_off():
    history = conversation(50, size=1000)
    assert trim_history(history, max_chars=0) == history


def test_a_long_conversation_keeps_the_end_and_starts_with_typed_text():
    history = conversation(40, size=500)
    trimmed = trim_history(history, max_chars=8000)
    assert len(trimmed) < len(history)
    assert trimmed[-1] == history[-1]  # the newest message is kept
    first = trimmed[0]
    assert first["role"] == "user" and isinstance(first["content"], str)


def test_no_tool_result_is_left_without_its_tool_use():
    for turns in range(5, 40):
        trimmed = trim_history(conversation(turns, size=300), max_chars=4000)
        uses = {
            b["id"]
            for m in trimmed
            if isinstance(m["content"], list)
            for b in m["content"]
            if b["type"] == "tool_use"
        }
        results = {
            b["tool_use_id"]
            for m in trimmed
            if isinstance(m["content"], list)
            for b in m["content"]
            if b["type"] == "tool_result"
        }
        assert results <= uses, f"orphan tool_result with {turns} turns"


def test_the_start_moves_rarely_so_the_cache_prefix_stays_the_same():
    full = conversation(60, size=300)  # 240 messages, grown one message at a time
    cuts = []
    for n in range(1, len(full) + 1):
        history = full[:n]
        cuts.append(n - len(trim_history(history, max_chars=6000)))
    changes = sum(1 for a, b in pairwise(cuts) if a != b)
    active = sum(1 for c in cuts if c > 0)
    assert cuts == sorted(cuts)  # the start never moves back
    assert active > 100  # trimming was really working for most of the growth
    assert changes <= 240 // 10 + 2  # a new start at most once per `step` messages
    # a naive "keep the last N" would change the start at every one of the `active` requests
    assert changes < active / 4


def test_the_newest_question_is_kept_even_if_it_alone_is_too_big():
    history = conversation(3) + [{"role": "user", "content": "x" * 50_000}]
    trimmed = trim_history(history, max_chars=1000)
    assert trimmed[-1]["content"] == "x" * 50_000


# ---- /chat: the model sees the end, the database keeps all -------------------------------

ME = "tg-trim-1"


def run(coro):
    async def wrapper():
        try:
            return await coro
        finally:
            await engine.dispose()

    return asyncio.run(wrapper())


async def _clean():
    async with SessionLocal() as s:
        await s.execute(delete(Message).where(Message.customer_id == ME))
        await s.execute(delete(CustomerState).where(CustomerState.customer_id == ME))
        await s.commit()


@pytest.fixture(autouse=True)
def clean(monkeypatch):
    monkeypatch.setattr(settings, "api_key", "test-key")
    monkeypatch.setattr(settings, "daily_message_limit", 0)
    run(_clean())
    yield
    run(_clean())


def test_chat_trims_what_the_model_sees_but_stores_everything(monkeypatch):
    seen = {}

    async def fake_answer(client, ctx, history):
        seen["history"] = list(history)
        history.append({"role": "assistant", "content": "ok"})
        return "ok"

    monkeypatch.setattr(main, "answer", fake_answer)
    monkeypatch.setattr(settings, "max_history_chars", 5000)

    async def go():
        from app.history import save_messages

        async with SessionLocal() as s:
            await save_messages(s, ME, "c-long", conversation(40, size=400))
        transport = httpx.ASGITransport(app=app)
        async with httpx.AsyncClient(transport=transport, base_url="http://t") as http:
            response = await http.post(
                "/chat",
                headers={"X-API-Key": "test-key"},
                json={"customer_id": ME, "conversation_id": "c-long", "message": "and now?"},
            )
        async with SessionLocal() as s:
            stored = (
                await s.execute(
                    select(func.count()).select_from(Message).where(Message.customer_id == ME)
                )
            ).scalar_one()
        return response, stored

    response, stored = run(go())
    assert response.status_code == 200  # no 409: the DB count was used, not the trimmed one
    assert len(seen["history"]) < 160  # trimmed
    assert seen["history"][-1] == {"role": "user", "content": "and now?"}
    assert stored == 160 + 2  # all 160 old messages, plus the new question and the answer


def test_old_thinking_blocks_are_dropped_but_answers_and_tool_calls_stay():
    from app.history import _without_thinking

    blocks = [
        {"type": "thinking", "thinking": "", "signature": "abc"},
        {"type": "text", "text": "Hello"},
        {"type": "tool_use", "id": "t1", "name": "get_order_status", "input": {}},
    ]
    assert _without_thinking(blocks) == blocks[1:]
    assert _without_thinking("typed text") == "typed text"  # a customer message is untouched
    only_thought = [{"type": "thinking", "thinking": "", "signature": "abc"}]
    assert _without_thinking(only_thought) == only_thought  # never leave an empty message
