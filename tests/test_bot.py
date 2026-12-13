"""ask_agent without Telegram and without the API: httpx.MockTransport plays the API."""

import asyncio

import httpx
import pytest

from app.bot import ask_agent
from app.config import settings


def run_with(handler, *args):
    async def go():
        async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as http:
            return await ask_agent(http, *args)

    return asyncio.run(go())


@pytest.fixture(autouse=True)
def keys(monkeypatch):
    monkeypatch.setattr(settings, "api_key", "secret-key")
    monkeypatch.setattr(settings, "api_url", "http://api.test")


def test_success_returns_the_answer_and_sends_key_and_ids():
    seen = {}

    def handler(request: httpx.Request) -> httpx.Response:
        seen["url"] = str(request.url)
        seen["key"] = request.headers["X-API-Key"]
        seen["body"] = request.read().decode()
        return httpx.Response(200, json={"answer": "Hello!"})

    assert run_with(handler, "tg-1", "tg-1-2026-12-13", "hi") == "Hello!"
    assert seen["url"] == "http://api.test/chat"
    assert seen["key"] == "secret-key"
    assert '"customer_id":"tg-1"' in seen["body"].replace(" ", "")
    assert "tg-1-2026-12-13" in seen["body"]


def test_409_asks_to_send_again():
    answer = run_with(lambda r: httpx.Response(409), "tg-1", "c", "hi")
    assert "send it again" in answer


@pytest.mark.parametrize("status", [401, 422, 500])
def test_other_api_errors_give_a_friendly_text_without_details(status):
    answer = run_with(lambda r: httpx.Response(status, text="secret traceback"), "tg-1", "c", "hi")
    assert "went wrong" in answer
    assert "secret" not in answer


def test_timeout_gives_a_friendly_text():
    def handler(request):
        raise httpx.ReadTimeout("slow", request=request)

    assert "too long" in run_with(handler, "tg-1", "c", "hi")


def test_api_down_gives_a_friendly_text():
    def handler(request):
        raise httpx.ConnectError("refused", request=request)

    assert "went wrong" in run_with(handler, "tg-1", "c", "hi")


def test_too_long_message_never_reaches_the_api():
    def handler(request):
        raise AssertionError("the API must not be called")

    assert "too long" in run_with(handler, "tg-1", "c", "x" * 2001)


def test_429_tells_the_customer_to_come_back_tomorrow():
    answer = run_with(lambda r: httpx.Response(429), "tg-1", "c", "hi")
    assert "tomorrow" in answer
