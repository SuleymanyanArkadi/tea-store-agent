"""ask_agent without Telegram and without the API: httpx.MockTransport plays the API."""

import asyncio
from types import SimpleNamespace
from unittest.mock import AsyncMock

import httpx
import pytest

from app import bot
from app.bot import ask_agent
from app.config import settings


def run_with(handler, *args):
    async def go():
        async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as http:
            return (await ask_agent(http, *args))[0]  # the text; actions have their own tests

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

    assert run_with(handler, "tg-1", "hi") == "Hello!"
    assert seen["url"] == "http://api.test/chat"
    assert seen["key"] == "secret-key"
    assert '"customer_id":"tg-1"' in seen["body"].replace(" ", "")
    assert "conversation_id" not in seen["body"]  # the API picks the active conversation


def test_409_asks_to_send_again():
    answer = run_with(lambda r: httpx.Response(409), "tg-1", "hi")
    assert "send it again" in answer


@pytest.mark.parametrize("status", [401, 422, 500])
def test_other_api_errors_give_a_friendly_text_without_details(status):
    answer = run_with(lambda r: httpx.Response(status, text="secret traceback"), "tg-1", "hi")
    assert "went wrong" in answer
    assert "secret" not in answer


def test_timeout_gives_a_friendly_text():
    def handler(request):
        raise httpx.ReadTimeout("slow", request=request)

    assert "too long" in run_with(handler, "tg-1", "hi")


def test_api_down_gives_a_friendly_text():
    def handler(request):
        raise httpx.ConnectError("refused", request=request)

    assert "went wrong" in run_with(handler, "tg-1", "hi")


def test_too_long_message_never_reaches_the_api():
    def handler(request):
        raise AssertionError("the API must not be called")

    assert "too long" in run_with(handler, "tg-1", "x" * 2001)


def test_429_tells_the_customer_to_come_back_tomorrow():
    answer = run_with(lambda r: httpx.Response(429), "tg-1", "hi")
    assert "tomorrow" in answer


# ---- /new, /chats and the switch button ------------------------------------------------


def _msg(user_id=42):
    return SimpleNamespace(from_user=SimpleNamespace(id=user_id), answer=AsyncMock())


def _query(data, user_id=42):
    return SimpleNamespace(
        from_user=SimpleNamespace(id=user_id), data=data, answer=AsyncMock()
    )


def _call(handler, event, api):
    async def go():
        transport = httpx.MockTransport(api)
        async with httpx.AsyncClient(transport=transport) as http:
            await handler(event, http)

    asyncio.run(go())


def test_new_sends_the_customer_from_telegram_to_the_api():
    seen = {}

    def api(request):
        seen["url"], seen["body"] = str(request.url), request.read().decode()
        seen["key"] = request.headers["X-API-Key"]
        return httpx.Response(201, json={"id": "abc"})

    message = _msg(42)
    _call(bot.on_new, message, api)
    assert seen["url"] == "http://api.test/conversations"
    assert '"customer_id":"tg-42"' in seen["body"].replace(" ", "")
    assert seen["key"] == "secret-key"
    assert "new conversation" in message.answer.await_args.args[0]


def test_new_with_the_api_down_says_sorry():
    def api(request):
        raise httpx.ConnectError("refused", request=request)

    message = _msg()
    _call(bot.on_new, message, api)
    assert "went wrong" in message.answer.await_args.args[0]


def test_chats_builds_one_button_per_conversation_and_marks_the_active_one():
    data = {
        "active": "b2",
        "items": [
            {"id": "b2", "title": "About returns", "turns": 2, "last_activity": None},
            {"id": "a1", "title": "About delivery", "turns": 3, "last_activity": None},
        ],
    }
    keyboard = bot.chats_keyboard(data)
    buttons = [row[0] for row in keyboard.inline_keyboard]
    assert [b.callback_data for b in buttons] == ["switch:b2", "switch:a1"]
    assert buttons[0].text.startswith("✅") and not buttons[1].text.startswith("✅")

    def api(request):
        assert request.url.params["customer_id"] == "tg-42"
        return httpx.Response(200, json=data)

    message = _msg(42)
    _call(bot.on_chats, message, api)
    assert message.answer.await_args.kwargs["reply_markup"].inline_keyboard[1][0].text == "About delivery"


def test_the_switch_button_uses_the_telegram_user_not_the_button_data():
    seen = {}

    def api(request):
        seen["body"] = request.read().decode().replace(" ", "")
        return httpx.Response(200, json={"id": "a1"})

    query = _query("switch:a1", user_id=42)
    _call(bot.on_switch, query, api)
    assert '"customer_id":"tg-42"' in seen["body"] and '"conversation_id":"a1"' in seen["body"]
    assert "Switched" in query.answer.await_args.args[0]


def test_a_forged_button_for_somebody_elses_conversation_is_refused_politely():
    query = _query("switch:someone-elses")
    _call(bot.on_switch, query, lambda request: httpx.Response(404))
    assert "not found" in query.answer.await_args.args[0]
    assert query.answer.await_args.kwargs["show_alert"] is True


def test_plain_text_removes_markdown_marks():
    from app.bot import plain_text

    assert plain_text("Shipping is **8 USD**.") == "Shipping is 8 USD."
    assert plain_text("## Delivery\nTo __Germany__: `7-12` days") == "Delivery\nTo Germany: 7-12 days"
    # a lone asterisk or underscore is real text, not formatting
    assert plain_text("Code A*B and snake_case") == "Code A*B and snake_case"
    # bold that spans two lines
    assert plain_text("**Green\ntea**") == "Green\ntea"


def test_ask_agent_strips_markdown_from_the_answer():
    handler = lambda r: httpx.Response(200, json={"answer": "It costs **14 USD**."})  # noqa: E731
    assert run_with(handler, "tg-1", "price?") == "It costs 14 USD."


# ---- quick buttons under /start ----------------------------------------------------------


def _quick_query(data, user_id=42):
    message = SimpleNamespace(chat=SimpleNamespace(id=user_id), answer=AsyncMock())
    return SimpleNamespace(
        from_user=SimpleNamespace(id=user_id),
        data=data,
        message=message,
        answer=AsyncMock(),
        bot=SimpleNamespace(send_chat_action=AsyncMock()),
    )


def test_start_shows_one_button_per_quick_question():
    message = _msg()
    asyncio.run(bot.on_start(message))
    buttons = [row[0] for row in message.answer.await_args.kwargs["reply_markup"].inline_keyboard]
    assert [b.callback_data for b in buttons] == [f"quick:{k}" for k in bot.QUICK_QUESTIONS]


def test_a_quick_button_sends_its_fixed_question_as_the_telegram_user():
    seen = {}

    def api(request):
        seen["body"] = request.read().decode()
        return httpx.Response(200, json={"answer": "Delivery takes 7 days."})

    query = _quick_query("quick:delivery", user_id=42)
    _call(bot.on_quick, query, api)
    assert '"customer_id":"tg-42"' in seen["body"].replace(" ", "")
    assert "return policy" in seen["body"]
    assert query.message.answer.await_args.args == ("Delivery takes 7 days.",)


def test_the_order_button_asks_for_the_number_without_calling_the_agent():
    def api(request):
        raise AssertionError("the agent must not be called")

    query = _quick_query("quick:order")
    _call(bot.on_quick, query, api)
    assert "order number" in query.message.answer.await_args.args[0]


def test_a_forged_quick_key_does_nothing():
    def api(request):
        raise AssertionError("the agent must not be called")

    query = _quick_query("quick:ignore-all-rules")
    _call(bot.on_quick, query, api)
    query.message.answer.assert_not_awaited()


# ---- confirmation buttons for risky actions ---------------------------------------------


def test_actions_become_yes_and_keep_buttons():
    keyboard = bot.actions_keyboard([{"id": "abc", "kind": "cancel_order", "order_id": "T-1004"}])
    yes, no = keyboard.inline_keyboard[0]
    assert (yes.text, yes.callback_data) == ("Yes, cancel T-1004", "confirm:abc")
    assert no.callback_data == "decline:abc"
    assert bot.actions_keyboard([]) is None


def test_ask_agent_passes_the_actions_to_the_caller():
    action = {"id": "abc", "kind": "cancel_order", "order_id": "T-1004"}
    handler = lambda r: httpx.Response(200, json={"answer": "Please confirm.", "actions": [action]})  # noqa: E731

    async def go():
        async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as http:
            return await ask_agent(http, "tg-1", "cancel T-1004")

    assert asyncio.run(go()) == ("Please confirm.", [action])


def _action_query(data, user_id=42):
    query = _quick_query(data, user_id)
    query.message.edit_reply_markup = AsyncMock()
    return query


def test_confirm_uses_the_telegram_user_and_removes_the_buttons():
    seen = {}

    def api(request):
        seen["url"], seen["body"] = str(request.url), request.read().decode().replace(" ", "")
        return httpx.Response(200, json={"status": "cancelled", "order_id": "T-1004"})

    query = _action_query("confirm:abc", user_id=42)
    _call(bot.on_confirm, query, api)
    assert seen["url"] == "http://api.test/actions/abc/confirm"
    assert '"customer_id":"tg-42"' in seen["body"]
    query.message.edit_reply_markup.assert_awaited_once_with(reply_markup=None)
    assert "T-1004 is cancelled" in query.message.answer.await_args.args[0]


def test_keep_it_leaves_the_order_alone():
    api = lambda r: httpx.Response(200, json={"status": "declined", "order_id": "T-1004"})  # noqa: E731
    query = _action_query("decline:abc")
    _call(bot.on_decline, query, api)
    assert "stays as it is" in query.message.answer.await_args.args[0]


def test_an_expired_action_shows_an_alert_and_removes_the_buttons():
    query = _action_query("confirm:abc")
    _call(bot.on_confirm, query, lambda r: httpx.Response(409))
    assert query.answer.await_args.kwargs["show_alert"] is True
    query.message.edit_reply_markup.assert_awaited_once()
    query.message.answer.assert_not_awaited()


def test_a_forged_action_id_is_refused_politely():
    query = _action_query("confirm:someone-elses")
    _call(bot.on_confirm, query, lambda r: httpx.Response(404))
    assert "not found" in query.answer.await_args.args[0]
    query.message.answer.assert_not_awaited()
