"""Cancelling needs the customer's button: real test DB for the logic, ASGI for the endpoints.

The test rows have their own ids (TA-*, tg-act-*) and are removed after every test,
so these tests never skip and never touch other data.
"""

import asyncio
from datetime import UTC, datetime, timedelta

import httpx
import pytest
from sqlalchemy import delete, select

from app import main
from app.actions import (
    ActionNotFound,
    ActionNotPending,
    confirm_action,
    decline_action,
    request_cancellation,
)
from app.config import settings
from app.db import SessionLocal, engine
from app.main import app
from app.models import CustomerState, Message, Order, PendingAction

ME, OTHER = "tg-act-1", "tg-act-2"


def run(coro):
    async def wrapper():
        try:
            return await coro
        finally:
            await engine.dispose()

    return asyncio.run(wrapper())


async def _clean():
    async with SessionLocal() as s:
        await s.execute(delete(PendingAction).where(PendingAction.customer_id.like("tg-act-%")))
        await s.execute(delete(Message).where(Message.customer_id.like("tg-act-%")))
        await s.execute(delete(CustomerState).where(CustomerState.customer_id.like("tg-act-%")))
        await s.execute(delete(Order).where(Order.id.like("TA-%")))
        await s.commit()


@pytest.fixture(autouse=True)
def orders(monkeypatch):
    monkeypatch.setattr(settings, "api_key", "test-key")

    async def setup():
        await _clean()
        async with SessionLocal() as s:
            s.add_all(
                [
                    Order(id="TA-1", customer_id=ME, status="processing"),
                    Order(id="TA-2", customer_id=ME, status="shipped"),
                ]
            )
            await s.commit()

    run(setup())
    yield
    run(_clean())


async def _status(order_id="TA-1") -> str:
    async with SessionLocal() as s:
        return (await s.get(Order, order_id)).status


async def _request(order_id="TA-1", customer=ME) -> dict:
    async with SessionLocal() as s:
        return await request_cancellation(s, customer, "c1", order_id)


async def _confirm(action_id, customer=ME) -> dict:
    async with SessionLocal() as s:
        return await confirm_action(s, action_id, customer)


def test_a_request_alone_cancels_nothing():
    async def go():
        res = await _request()
        assert res["status"] == "awaiting_confirmation"
        assert await _status() == "processing"

    run(go())


def test_confirm_cancels_and_a_double_tap_does_not_run_twice():
    async def go():
        action_id = (await _request())["action_id"]
        first = await _confirm(action_id)
        second = await _confirm(action_id)
        assert first["status"] == second["status"] == "cancelled"
        assert await _status() == "cancelled"

    run(go())


def test_somebody_elses_action_is_not_found_and_changes_nothing():
    async def go():
        action_id = (await _request())["action_id"]
        with pytest.raises(ActionNotFound):
            await _confirm(action_id, customer=OTHER)
        assert await _status() == "processing"

    run(go())


def test_decline_keeps_the_order_and_closes_the_request():
    async def go():
        action_id = (await _request())["action_id"]
        async with SessionLocal() as s:
            assert (await decline_action(s, action_id, ME))["status"] == "declined"
        with pytest.raises(ActionNotPending):
            await _confirm(action_id)
        assert await _status() == "processing"

    run(go())


def test_an_old_request_has_expired():
    async def go():
        action_id = (await _request())["action_id"]
        async with SessionLocal() as s:
            action = await s.get(PendingAction, action_id)
            action.created_at = datetime.now(UTC) - timedelta(minutes=16)
            await s.commit()
        with pytest.raises(ActionNotPending):
            await _confirm(action_id)
        assert await _status() == "processing"

    run(go())


def test_a_shipped_order_gets_no_request():
    async def go():
        res = await _request("TA-2")
        assert "error" in res
        async with SessionLocal() as s:
            rows = (await s.execute(select(PendingAction))).scalars().all()
            assert [r for r in rows if r.customer_id == ME] == []

    run(go())


def test_the_agent_cannot_request_somebody_elses_order():
    async def go():
        assert await _request("TA-1", customer=OTHER) == {"error": "order not found"}

    run(go())


def test_a_newer_request_replaces_the_older_one():
    async def go():
        old = (await _request())["action_id"]
        new = (await _request())["action_id"]
        with pytest.raises(ActionNotPending):
            await _confirm(old)
        assert (await _confirm(new))["status"] == "cancelled"

    run(go())


def test_confirming_after_the_order_shipped_reports_failure_and_changes_nothing():
    async def go():
        action_id = (await _request())["action_id"]
        async with SessionLocal() as s:
            (await s.get(Order, "TA-1")).status = "shipped"
            await s.commit()
        result = await _confirm(action_id)
        assert "error" in result
        assert await _status() == "shipped"

    run(go())


# ---- endpoints ------------------------------------------------------------------------


def _api(method, path, **kwargs):
    async def go():
        transport = httpx.ASGITransport(app=app)
        async with httpx.AsyncClient(transport=transport, base_url="http://t") as http:
            return await http.request(method, path, headers={"X-API-Key": "test-key"}, **kwargs)

    return run(go())


def test_chat_returns_the_actions_the_tool_queued(monkeypatch):
    async def fake_answer(client, ctx, history):
        ctx.actions.append({"id": "abc", "kind": "cancel_order", "order_id": "TA-1"})
        history.append({"role": "assistant", "content": "Please confirm."})
        return "Please confirm."

    monkeypatch.setattr(main, "answer", fake_answer)
    response = _api("POST", "/chat", json={"customer_id": ME, "message": "cancel TA-1"})
    assert response.status_code == 200
    assert response.json()["actions"] == [{"id": "abc", "kind": "cancel_order", "order_id": "TA-1"}]


def test_confirm_endpoint_cancels_and_tells_the_agent_what_happened():
    action_id = run(_request())["action_id"]
    response = _api("POST", f"/actions/{action_id}/confirm", json={"customer_id": ME})
    assert response.status_code == 200
    assert response.json()["status"] == "cancelled"

    async def notes():
        async with SessionLocal() as s:
            rows = await s.execute(select(Message).where(Message.customer_id == ME))
            return [m.content for m in rows.scalars()]

    saved = run(notes())
    # recorded like the model's own check: a get_order_status call, its result, one sentence
    call = saved[0][0]
    result = saved[1][0]
    assert call["type"] == "tool_use" and call["name"] == "get_order_status"
    assert result["type"] == "tool_result" and result["tool_use_id"] == call["id"]
    assert '"status": "cancelled"' in result["content"]
    assert saved[2][0]["text"] == "Done: order TA-1 is cancelled."


def test_confirm_endpoint_hides_other_customers_actions():
    action_id = run(_request())["action_id"]
    response = _api("POST", f"/actions/{action_id}/confirm", json={"customer_id": OTHER})
    assert response.status_code == 404
    assert run(_status()) == "processing"


def test_confirm_endpoint_needs_the_api_key():
    async def go():
        transport = httpx.ASGITransport(app=app)
        async with httpx.AsyncClient(transport=transport, base_url="http://t") as http:
            return await http.post("/actions/x/confirm", json={"customer_id": ME})

    assert run(go()).status_code == 401


def test_confirming_a_declined_action_is_409():
    action_id = run(_request())["action_id"]
    _api("POST", f"/actions/{action_id}/decline", json={"customer_id": ME})
    response = _api("POST", f"/actions/{action_id}/confirm", json={"customer_id": ME})
    assert response.status_code == 409
    assert run(_status()) == "processing"
