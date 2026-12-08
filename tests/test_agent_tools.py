"""Tests for the tools of the real agent (app/agent.py).

None of these tests touch the database or the Anthropic API:
we replace `search` and `SessionLocal` with fakes (monkeypatch).
run_tool is async and we have no pytest-asyncio, so each test calls asyncio.run(...).
"""

import asyncio
import json

from app import agent
from app.agent import TOOLS, run_tool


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


CHUNK = {"source": "returns.md", "title": "Opened tea", "text": "We cannot take back opened tea."}


def test_search_knowledge_returns_chunks_as_json(monkeypatch):
    # Regression test: the wrapper once crashed with "'dict' object has no attribute 'source'".
    use_fake_search(monkeypatch, [CHUNK])
    text, is_error = asyncio.run(run_tool("search_knowledge", {"query": "opened tea"}))
    assert not is_error
    assert json.loads(text) == [CHUNK]


def test_search_knowledge_passes_the_query_to_search(monkeypatch):
    queries = use_fake_search(monkeypatch, [CHUNK])
    asyncio.run(run_tool("search_knowledge", {"query": "can I return tea?"}))
    assert queries == ["can I return tea?"]


def test_search_knowledge_nothing_found_is_a_clear_signal_not_an_error(monkeypatch):
    use_fake_search(monkeypatch, [])
    text, is_error = asyncio.run(run_tool("search_knowledge", {"query": "bitcoin"}))
    assert not is_error  # "no results" is data for the model, not a failure
    assert json.loads(text) == [{"error": "no relevant knowledge found"}]


def test_search_knowledge_empty_query_is_rejected_before_search(monkeypatch):
    queries = use_fake_search(monkeypatch, [CHUNK])
    _, is_error = asyncio.run(run_tool("search_knowledge", {"query": ""}))
    assert is_error
    assert queries == []  # search was never called


def test_search_knowledge_missing_query_is_an_error(monkeypatch):
    use_fake_search(monkeypatch, [CHUNK])
    _, is_error = asyncio.run(run_tool("search_knowledge", {}))
    assert is_error


def test_unknown_tool_name_is_an_error():
    _, is_error = asyncio.run(run_tool("no_such_tool", {}))
    assert is_error


def test_tool_that_raises_is_reported_as_error_not_crash(monkeypatch):
    async def broken_search(session, query, limit=4):
        raise RuntimeError("database is down")

    monkeypatch.setattr(agent, "SessionLocal", FakeSession)
    monkeypatch.setattr(agent, "search", broken_search)
    text, is_error = asyncio.run(run_tool("search_knowledge", {"query": "tea"}))
    assert is_error
    assert "database is down" in text


def test_delivery_time_known_and_unknown_country():
    text, is_error = asyncio.run(run_tool("get_delivery_time", {"country": "Germany"}))
    assert not is_error
    assert json.loads(text) == {"business_days": "3-5"}

    text, is_error = asyncio.run(run_tool("get_delivery_time", {"country": "Japan"}))
    assert not is_error  # "we do not deliver there" is an answer, not a failure
    assert "error" in json.loads(text)


def test_every_tool_definition_has_a_registered_function():
    # If you add a tool to TOOLS but forget REGISTRY (or the other way round), this fails.
    assert {tool["name"] for tool in TOOLS} == set(agent.REGISTRY)
