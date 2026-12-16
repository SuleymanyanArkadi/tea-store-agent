"""Conversation history in the database (REAL database, table `messages` must be empty)."""

import asyncio
import json

import pytest
from anthropic.types import TextBlock, ToolUseBlock
from sqlalchemy import delete, text

from app.db import SessionLocal, engine
from app.history import ConversationChanged, load_history, save_messages
from app.models import Message


def run(coro):
    async def wrapper():
        try:
            return await coro
        finally:
            await engine.dispose()

    return asyncio.run(wrapper())


@pytest.fixture(autouse=True)
def empty_messages():
    async def count():
        async with SessionLocal() as s:
            return (await s.execute(text("SELECT count(*) FROM messages"))).scalar_one()

    if run(count()) != 0:
        pytest.skip("messages table is not empty: refusing to touch real data")
    yield

    async def clean():
        async with SessionLocal() as s:
            await s.execute(delete(Message))
            await s.commit()

    run(clean())


async def _save(customer, conversation, messages):
    async with SessionLocal() as s:
        await save_messages(s, customer, conversation, messages)


async def _load(customer, conversation):
    async with SessionLocal() as s:
        return await load_history(s, customer, conversation)


# What one real turn with a tool looks like inside answer(): strings, SDK objects, dicts.
TURN = [
    {"role": "user", "content": "Where is my order T-1002?"},
    {
        "role": "assistant",
        "content": [
            ToolUseBlock(
                id="toolu_1", name="get_order_status", input={"order_id": "T-1002"}, type="tool_use"
            )
        ],
    },
    {
        "role": "user",
        "content": [
            {
                "type": "tool_result",
                "tool_use_id": "toolu_1",
                "content": '{"status": "shipped"}',
                "is_error": False,
            }
        ],
    },
    {"role": "assistant", "content": [TextBlock(text="It has shipped.", type="text")]},
]


def test_empty_conversation_gives_empty_history():
    assert run(_load("tg-100", "nothing-here")) == []


def test_a_whole_turn_comes_back_in_the_same_order_with_the_same_roles():
    async def go():
        await _save("tg-100", "c1", TURN)
        history = await _load("tg-100", "c1")
        assert [m["role"] for m in history] == ["user", "assistant", "user", "assistant"]
        assert history[0]["content"] == "Where is my order T-1002?"

    run(go())


def test_sdk_objects_come_back_as_plain_json_dicts():
    async def go():
        await _save("tg-100", "c1", TURN)
        history = await _load("tg-100", "c1")
        tool_use = history[1]["content"][0]
        assert isinstance(tool_use, dict)
        assert tool_use["type"] == "tool_use" and tool_use["input"] == {"order_id": "T-1002"}
        assert history[3]["content"][0]["text"] == "It has shipped."
        json.dumps(history)  # the whole history is plain JSON again

    run(go())


def test_saving_in_two_steps_keeps_the_order():
    async def go():
        await _save("tg-100", "c1", TURN[:2])
        await _save("tg-100", "c1", TURN[2:])
        history = await _load("tg-100", "c1")
        assert [m["role"] for m in history] == ["user", "assistant", "user", "assistant"]

    run(go())


def test_customers_and_conversations_do_not_see_each_other():
    async def go():
        await _save("tg-100", "c1", [{"role": "user", "content": "mine"}])
        await _save(
            "tg-200", "c1", [{"role": "user", "content": "someone else, same conversation id"}]
        )
        await _save("tg-100", "c2", [{"role": "user", "content": "other conversation"}])
        assert [m["content"] for m in await _load("tg-100", "c1")] == ["mine"]
        assert [m["content"] for m in await _load("tg-200", "c1")] == [
            "someone else, same conversation id"
        ]

    run(go())


# ---- two writers at the same time -------------------------------------------------------


def _marks(rows) -> list[str]:
    return ["A" if "A:" in str(r["content"]) or "tu_A" in str(r["content"]) else "B" for r in rows]


def _turn(tag: str) -> list[dict]:
    return [
        {"role": "user", "content": f"{tag}: question"},
        {
            "role": "assistant",
            "content": [ToolUseBlock(id=f"tu_{tag}", name="x", input={}, type="tool_use")],
        },
        {
            "role": "user",
            "content": [{"type": "tool_result", "tool_use_id": f"tu_{tag}", "content": "r"}],
        },
        {"role": "assistant", "content": [TextBlock(text=f"{tag}: answer", type="text")]},
    ]


def test_simultaneous_saves_never_interleave_the_rows():
    # Before the lock: about 27% of such rounds interleaved A and B rows.
    async def go():
        for _ in range(60):
            await asyncio.gather(_save("tg-100", "r", _turn("A")), _save("tg-100", "r", _turn("B")))
            marks = _marks(await _load("tg-100", "r"))
            assert marks in (["A"] * 4 + ["B"] * 4, ["B"] * 4 + ["A"] * 4), marks
            async with SessionLocal() as s:
                await s.execute(delete(Message))
                await s.commit()

    run(go())


def test_second_writer_with_a_stale_view_is_refused_and_saves_nothing():
    async def save_expecting(tag):
        async with SessionLocal() as s:
            await save_messages(s, "tg-100", "r", _turn(tag), expected_count=0)

    async def go():
        results = await asyncio.gather(
            save_expecting("A"), save_expecting("B"), return_exceptions=True
        )
        refused = [r for r in results if isinstance(r, ConversationChanged)]
        assert len(refused) == 1 and results.count(None) == 1  # exactly one winner
        assert len(await _load("tg-100", "r")) == 4  # the loser saved nothing, not even half

    run(go())


def test_expected_count_matches_when_nobody_else_wrote():
    async def go():
        await _save("tg-100", "r", _turn("A"))
        async with SessionLocal() as s:
            await save_messages(s, "tg-100", "r", _turn("B"), expected_count=4)
        assert len(await _load("tg-100", "r")) == 8

    run(go())
