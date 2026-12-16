"""Tests for the tools of the real agent (app/agent.py).

None of these tests touch the database or the Anthropic API:
we replace `search` and `SessionLocal` with fakes (monkeypatch).
run_tool is async and we have no pytest-asyncio, so each test calls asyncio.run(...).
"""

import asyncio
import json

from app import agent
from app.agent import TOOLS, RequestContext, run_tool


class FakeSession:
    """Stands in for SessionLocal(): works in `async with`, does nothing."""

    async def __aenter__(self):
        return self

    async def __aexit__(self, *exc):
        return False


def use_fake_search(monkeypatch, chunks: list[dict]) -> list[str]:
    """Replace the database search with a fake. Return a list that records each query."""
    queries: list[str] = []

    async def fake_search(session, query, limit=4):
        queries.append(query)
        return chunks

    monkeypatch.setattr(agent, "SessionLocal", FakeSession)
    monkeypatch.setattr(agent, "search", fake_search)
    return queries


CUSTOMER = RequestContext(customer_id="tg-100", conversation_id="c1")
STRANGER = RequestContext(customer_id="tg-200", conversation_id="c2")
CHUNK = {"source": "returns.md", "title": "Opened tea", "text": "We cannot take back opened tea."}


def test_search_knowledge_returns_chunks_as_json(monkeypatch):
    # Regression test: the wrapper once crashed with "'dict' object has no attribute 'source'".
    use_fake_search(monkeypatch, [CHUNK])
    text, is_error = asyncio.run(run_tool("search_knowledge", {"query": "opened tea"}, CUSTOMER))
    assert not is_error
    assert json.loads(text) == [CHUNK]


def test_search_knowledge_passes_the_query_to_search(monkeypatch):
    queries = use_fake_search(monkeypatch, [CHUNK])
    asyncio.run(run_tool("search_knowledge", {"query": "can I return tea?"}, CUSTOMER))
    assert queries == ["can I return tea?"]


def test_search_knowledge_nothing_found_is_a_clear_signal_not_an_error(monkeypatch):
    use_fake_search(monkeypatch, [])
    text, is_error = asyncio.run(run_tool("search_knowledge", {"query": "bitcoin"}, CUSTOMER))
    assert not is_error  # "no results" is data for the model, not a failure
    assert json.loads(text) == [{"error": "no relevant knowledge found"}]


def test_search_knowledge_empty_query_is_rejected_before_search(monkeypatch):
    queries = use_fake_search(monkeypatch, [CHUNK])
    _, is_error = asyncio.run(run_tool("search_knowledge", {"query": ""}, CUSTOMER))
    assert is_error
    assert queries == []  # search was never called


def test_search_knowledge_missing_query_is_an_error(monkeypatch):
    use_fake_search(monkeypatch, [CHUNK])
    _, is_error = asyncio.run(run_tool("search_knowledge", {}, CUSTOMER))
    assert is_error


def test_unknown_tool_name_is_an_error():
    _, is_error = asyncio.run(run_tool("no_such_tool", {}, CUSTOMER))
    assert is_error


def test_tool_that_raises_is_reported_as_error_not_crash(monkeypatch):
    async def broken_search(session, query, limit=4):
        raise RuntimeError("database is down")

    monkeypatch.setattr(agent, "SessionLocal", FakeSession)
    monkeypatch.setattr(agent, "search", broken_search)
    text, is_error = asyncio.run(run_tool("search_knowledge", {"query": "tea"}, CUSTOMER))
    assert is_error
    assert "database is down" in text


def test_every_tool_definition_has_a_registered_function():
    # If you add a tool to TOOLS but forget REGISTRY (or the other way round), this fails.
    assert {tool["name"] for tool in TOOLS} == set(agent.REGISTRY)


class FakeOrder:
    id = "T-1002"
    status = "shipped"
    carrier = "DHL"
    eta = None
    delivered_on = None


def use_fake_orders(monkeypatch) -> list[tuple[str, str]]:
    """Fake get_order that behaves like the real one: only the owner (tg-100) sees T-1002."""
    calls: list[tuple[str, str]] = []

    async def fake_get_order(session, order_id, customer_id):
        calls.append((order_id, customer_id))
        return FakeOrder() if (order_id, customer_id) == ("T-1002", "tg-100") else None

    monkeypatch.setattr(agent, "SessionLocal", FakeSession)
    monkeypatch.setattr(agent, "get_order", fake_get_order)
    return calls


def test_order_status_owner_sees_the_order(monkeypatch):
    use_fake_orders(monkeypatch)
    text, is_error = asyncio.run(run_tool("get_order_status", {"order_id": "T-1002"}, CUSTOMER))
    assert not is_error
    assert json.loads(text)["status"] == "shipped"


def test_order_status_stranger_gets_the_same_answer_as_for_a_missing_order(monkeypatch):
    use_fake_orders(monkeypatch)
    stranger, _ = asyncio.run(run_tool("get_order_status", {"order_id": "T-1002"}, STRANGER))
    missing, _ = asyncio.run(run_tool("get_order_status", {"order_id": "T-9999"}, CUSTOMER))
    assert json.loads(stranger) == json.loads(missing) == {"error": "order not found"}


def test_customer_id_comes_from_the_code_not_from_the_model(monkeypatch):
    calls = use_fake_orders(monkeypatch)
    # The model tries to smuggle in another customer_id: the extra field must be ignored.
    asyncio.run(
        run_tool("get_order_status", {"order_id": "T-1002", "customer_id": "tg-100"}, STRANGER)
    )
    assert calls == [("T-1002", "tg-200")]


def test_the_model_is_not_shown_customer_id_in_any_tool_schema():
    for tool in TOOLS:
        assert "customer_id" not in tool["input_schema"].get("properties", {})


def use_fake_handoffs(monkeypatch) -> list[dict]:
    """Fake create_handoff: records what the code (not the model) passed in."""
    calls: list[dict] = []

    async def fake_create_handoff(session, reason, customer_id, conversation_id):
        calls.append(
            {"reason": reason, "customer_id": customer_id, "conversation_id": conversation_id}
        )
        return {"status": "handed_over"}

    monkeypatch.setattr(agent, "SessionLocal", FakeSession)
    monkeypatch.setattr(agent, "create_handoff", fake_create_handoff)
    return calls


def test_handoff_takes_customer_and_conversation_from_the_context(monkeypatch):
    calls = use_fake_handoffs(monkeypatch)
    # the model also tries to choose the customer: these extra fields must be ignored
    raw = {"reason": "wants a human", "customer_id": "tg-999", "conversation_id": "evil"}
    text, is_error = asyncio.run(run_tool("handoff_to_human", raw, CUSTOMER))
    assert not is_error
    assert json.loads(text) == {"status": "handed_over"}
    assert calls == [{"reason": "wants a human", "customer_id": "tg-100", "conversation_id": "c1"}]


def test_handoff_without_a_reason_is_rejected_before_the_database(monkeypatch):
    calls = use_fake_handoffs(monkeypatch)
    assert asyncio.run(run_tool("handoff_to_human", {"reason": ""}, CUSTOMER))[1]
    assert asyncio.run(run_tool("handoff_to_human", {"reason": "x" * 501}, CUSTOMER))[1]
    assert calls == []


def use_fake_request(monkeypatch, result: dict) -> list[tuple[str, str, str]]:
    calls: list[tuple[str, str, str]] = []

    async def fake_request_cancellation(session, customer_id, conversation_id, order_id):
        calls.append((customer_id, conversation_id, order_id))
        return result

    monkeypatch.setattr(agent, "SessionLocal", FakeSession)
    monkeypatch.setattr(agent, "request_cancellation", fake_request_cancellation)
    return calls


def test_request_cancellation_uses_the_customer_from_the_context(monkeypatch):
    calls = use_fake_request(monkeypatch, {"status": "already_cancelled"})
    raw = {"order_id": "T-1003", "customer_id": "tg-100"}  # the model tries to be someone else
    _text, is_error = asyncio.run(run_tool("request_cancellation", raw, STRANGER))
    assert not is_error
    assert calls == [("tg-200", STRANGER.conversation_id, "T-1003")]


def test_request_cancellation_queues_a_confirmation_for_the_channel(monkeypatch):
    use_fake_request(
        monkeypatch,
        {"status": "awaiting_confirmation", "action_id": "abc", "order_id": "T-1004"},
    )
    context = RequestContext(customer_id="tg-100", conversation_id="c1")
    asyncio.run(run_tool("request_cancellation", {"order_id": "T-1004"}, context))
    assert context.actions == [{"id": "abc", "kind": "cancel_order", "order_id": "T-1004"}]


def test_an_error_result_queues_no_confirmation(monkeypatch):
    use_fake_request(monkeypatch, {"error": "cannot cancel: order is 'shipped'"})
    context = RequestContext(customer_id="tg-100", conversation_id="c1")
    asyncio.run(run_tool("request_cancellation", {"order_id": "T-1002"}, context))
    assert context.actions == []


def test_the_model_has_no_tool_that_cancels_directly():
    assert "cancel_order" not in [tool["name"] for tool in TOOLS]
    assert "cancel_order" not in agent.REGISTRY


def test_request_cancellation_without_order_id_never_reaches_the_database(monkeypatch):
    calls = use_fake_request(monkeypatch, {"status": "awaiting_confirmation"})
    assert asyncio.run(run_tool("request_cancellation", {}, CUSTOMER))[1]
    assert calls == []
