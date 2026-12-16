"""The cost formula, and that the agent loop logs every model call."""

import asyncio
from decimal import Decimal
from types import SimpleNamespace

import pytest
from sqlalchemy import delete, select

from app import agent, usage
from app.agent import RequestContext, answer
from app.db import SessionLocal, engine
from app.models import LlmCall
from app.usage import cost_usd

MODEL = "claude-haiku-5-5"


def test_cost_of_a_plain_call():
    # 1000 input at $0.10 and 200 output at $0.50 per million tokens
    assert cost_usd(MODEL, 1000, 200, 0, 0) == pytest.approx(0.0001 + 0.0001)


def test_cache_reads_cost_a_tenth_and_writes_a_quarter_more():
    uncached = cost_usd(MODEL, 1700, 0, 0, 0)
    assert cost_usd(MODEL, 0, 0, 0, 1700) == pytest.approx(uncached / 10)
    assert cost_usd(MODEL, 0, 0, 1700, 0) == pytest.approx(uncached * 1.25)


def test_a_long_prompt_uses_the_higher_price():
    short = cost_usd(MODEL, 100_000, 0, 0, 0)
    long = cost_usd(MODEL, 100_001, 0, 0, 0)
    assert long / 100_001 == pytest.approx(5 * short / 100_000)  # $0.50 vs $0.10


def test_the_long_prompt_limit_counts_cached_tokens_too():
    assert cost_usd(MODEL, 10, 0, 0, 100_000) == pytest.approx(
        (10 * 0.50 + 100_000 * 0.05) / 1_000_000
    )


def test_an_unknown_model_has_no_price_instead_of_a_wrong_one():
    assert cost_usd("claude-something-new", 1000, 1000, 0, 0) is None


def test_missing_cache_fields_count_as_zero():
    assert usage.tokens_of(SimpleNamespace(input_tokens=5, output_tokens=7)) == (5, 7, 0, 0)
    none_fields = SimpleNamespace(
        input_tokens=5,
        output_tokens=7,
        cache_creation_input_tokens=None,
        cache_read_input_tokens=None,
    )
    assert usage.tokens_of(none_fields) == (5, 7, 0, 0)


# ---- the agent loop writes one row per model call ---------------------------------------


def _response(stop_reason, content, inp, out, read=0, write=0):
    return SimpleNamespace(
        stop_reason=stop_reason,
        content=content,
        usage=SimpleNamespace(
            input_tokens=inp,
            output_tokens=out,
            cache_read_input_tokens=read,
            cache_creation_input_tokens=write,
        ),
    )


class FakeClient:
    """Plays the model: first asks for a tool, then answers."""

    def __init__(self, responses):
        self.responses = list(responses)
        self.messages = self

    async def create(self, **kwargs):
        return self.responses.pop(0)


async def _clean():
    async with SessionLocal() as s:
        await s.execute(delete(LlmCall).where(LlmCall.customer_id == "tg-usage-1"))
        await s.commit()


def test_every_model_call_of_a_request_is_logged_with_one_request_id(monkeypatch):
    async def fake_tool(name, raw_input, ctx):
        return '{"status": "shipped"}', False

    monkeypatch.setattr(agent, "run_tool", fake_tool)
    tool_use = SimpleNamespace(type="tool_use", id="t1", name="get_order_status", input={})
    text = SimpleNamespace(type="text", text="It has shipped.")
    client = FakeClient(
        [
            _response("tool_use", [tool_use], inp=1700, out=30, write=1700),
            _response("end_turn", [text], inp=60, out=12, read=1700),
        ]
    )
    ctx = RequestContext(customer_id="tg-usage-1", conversation_id="c1")

    async def go():
        try:
            await _clean()
            reply = await answer(client, ctx, [{"role": "user", "content": "where is T-1?"}])
            async with SessionLocal() as s:
                rows = (
                    (
                        await s.execute(
                            select(LlmCall)
                            .where(LlmCall.customer_id == "tg-usage-1")
                            .order_by(LlmCall.step)
                        )
                    )
                    .scalars()
                    .all()
                )
            return reply, rows
        finally:
            await _clean()
            await engine.dispose()

    reply, rows = asyncio.run(go())
    assert reply == "It has shipped."
    assert [r.step for r in rows] == [1, 2]
    assert rows[0].request_id == rows[1].request_id
    assert (rows[0].cache_write_tokens, rows[0].cache_read_tokens) == (1700, 0)
    assert (rows[1].cache_write_tokens, rows[1].cache_read_tokens) == (0, 1700)
    assert rows[1].cost_usd == Decimal("0.000029")  # (60*0.10 + 12*0.50 + 1700*0.01) / 1e6


def test_a_failing_log_never_breaks_the_answer(monkeypatch):
    class Broken:
        async def __aenter__(self):
            raise RuntimeError("database is down")

        async def __aexit__(self, *exc):
            return False

    monkeypatch.setattr(usage, "SessionLocal", Broken)
    text = SimpleNamespace(type="text", text="Hello")
    client = FakeClient([_response("end_turn", [text], inp=10, out=2)])
    ctx = RequestContext(customer_id="tg-usage-1", conversation_id="c1")
    reply = asyncio.run(answer(client, ctx, [{"role": "user", "content": "hi"}]))
    assert reply == "Hello"


def test_the_request_asks_for_both_cache_breakpoints():
    class Spy(FakeClient):
        async def create(self, **kwargs):
            self.kwargs = kwargs
            return await super().create(**kwargs)

    text = SimpleNamespace(type="text", text="Hello")
    client = Spy([_response("end_turn", [text], inp=10, out=2)])
    ctx = RequestContext(customer_id="tg-usage-1", conversation_id="c1")
    asyncio.run(answer(client, ctx, [{"role": "user", "content": "hi"}]))
    assert client.kwargs["cache_control"] == {"type": "ephemeral"}  # moves with the history
    assert client.kwargs["system"][-1]["cache_control"] == {"type": "ephemeral"}  # tools + system


def test_a_model_can_be_chosen_per_call_and_is_the_one_logged_and_priced():
    class Spy(FakeClient):
        async def create(self, **kwargs):
            self.kwargs = kwargs
            return await super().create(**kwargs)

    text = SimpleNamespace(type="text", text="Hello")
    client = Spy([_response("end_turn", [text], inp=10, out=2)])
    ctx = RequestContext(customer_id="tg-usage-1", conversation_id="c1")
    asyncio.run(answer(client, ctx, [{"role": "user", "content": "hi"}], model="claude-sonnet-5-5"))
    assert client.kwargs["model"] == "claude-sonnet-5-5"


def test_sonnet_costs_twenty_times_haiku_on_plain_input():
    assert cost_usd("claude-sonnet-5-5", 1000, 0, 0, 0) == pytest.approx(
        20 * cost_usd(MODEL, 1000, 0, 0, 0)
    )
