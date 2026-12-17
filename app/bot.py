"""Telegram bot: a thin client of our API. Run (the API must be running):
    uv run python -m app.bot

The bot does not call the agent directly: it sends every message to POST /chat, like any
other channel. The API keeps history, locks and checks; the bot only says WHO is writing
(customer_id = tg-<Telegram user id>, which Telegram vouches for).

Customer commands: /new starts a new conversation, /chats lists them and switches.
Operator commands (only in the operator chat): /reply <id> <text>, /close <id>.
The operator chat may be a group with Topics: each handoff then has its own topic, the operator
just writes there to answer, and /close (no number) ends the conversation and closes the topic.
/chatid shows the id of the chat it is written in: use it to fill OPERATOR_CHAT_ID.
"""

import asyncio
import logging
import re

import httpx
from aiogram import Bot, Dispatcher, F
from aiogram.enums import ChatAction
from aiogram.exceptions import TelegramAPIError, TelegramBadRequest
from aiogram.filters import Command, CommandStart
from aiogram.types import CallbackQuery, InlineKeyboardButton, InlineKeyboardMarkup, Message

from app.config import settings
from app.operator import (
    CLOSED_MESSAGE,
    CLOSED_TOPIC_ICON,
    finished_topic_title,
    support_message,
)

logger = logging.getLogger(__name__)
dp = Dispatcher()

GREETING = (
    "Hi! I'm the Leaf & Cup assistant. Ask me about delivery, returns, brewing, "
    "or your order (send its number, for example T-1002).\n\n"
    "/new starts a new conversation, /chats shows your conversations."
)


def plain_text(text: str) -> str:
    """Safety net for Telegram, which shows Markdown marks literally: **bold** -> bold.

    The prompt already asks the model for plain text; this catches the times it forgets.
    A single '*' or '_' is left alone (it may be a real character, e.g. in a code or a name).
    """
    text = re.sub(r"\*\*(.+?)\*\*", r"\1", text, flags=re.DOTALL)
    text = re.sub(r"__(.+?)__", r"\1", text, flags=re.DOTALL)
    text = re.sub(r"`([^`]+)`", r"\1", text)
    return re.sub(r"^#{1,6}\s+", "", text, flags=re.MULTILINE)


async def ask_agent(http: httpx.AsyncClient, customer_id: str, text: str) -> tuple[str, list[dict]]:
    """Send the message to the API. Return (text for the customer, actions to confirm)."""
    if len(text) > 2000:
        return "Your message is too long, please shorten it to 2000 characters", []

    try:
        response = await http.post(
            f"{settings.api_url}/chat",
            headers={"X-API-Key": settings.api_key},
            # No conversation_id: the API uses the customer's active conversation.
            json={"customer_id": customer_id, "message": text},
        )
        if response.status_code == 409:
            return "I'm still answering your previous message, please send it again.", []
        if response.status_code == 429:
            return "You have reached today's message limit. Please come back tomorrow.", []

        response.raise_for_status()
        data = response.json()
        return plain_text(data["answer"]), data.get("actions", [])
    except httpx.TimeoutException:
        logger.warning("timeout")
        return "Sorry, this is taking too long. Please try again.", []
    except httpx.HTTPError:
        logger.exception("chat request failed")
        return "Sorry, something went wrong. Please try again later.", []


def actions_keyboard(actions: list[dict]) -> InlineKeyboardMarkup | None:
    """[Yes, cancel T-1004] [Keep it] for every action the agent asked to confirm."""
    rows = []
    for action in actions:
        rows.append(
            [
                InlineKeyboardButton(
                    text=f"Yes, cancel {action['order_id']}",
                    callback_data=f"confirm:{action['id']}",
                ),
                InlineKeyboardButton(text="Keep it", callback_data=f"decline:{action['id']}"),
            ]
        )
    return InlineKeyboardMarkup(inline_keyboard=rows) if rows else None


async def send_answer(message: Message, answer: str, actions: list[dict]) -> None:
    await message.answer(answer, reply_markup=actions_keyboard(actions))


# Quick buttons under the greeting. The button carries only a short KEY; the text that goes to
# the agent lives here, so a forged callback can never make the bot send arbitrary text.
# A value of None means "no agent needed, just answer".
QUICK_QUESTIONS = {
    "order": ("Track my order", None),
    "delivery": ("Delivery & returns", "How does delivery work and what is your return policy?"),
    "tea": ("Tea recommendations", "Which teas do you recommend? Please ask me what I like."),
    "human": ("Talk to a human", "I want to talk to a human operator."),
}
ORDER_PROMPT = "Send me your order number, for example T-1002, and I'll check its status."


def quick_keyboard() -> InlineKeyboardMarkup:
    rows = [
        [InlineKeyboardButton(text=title, callback_data=f"quick:{key}")]
        for key, (title, _) in QUICK_QUESTIONS.items()
    ]
    return InlineKeyboardMarkup(inline_keyboard=rows)


@dp.message(CommandStart(), F.chat.type == "private")
async def on_start(message: Message) -> None:
    await message.answer(GREETING, reply_markup=quick_keyboard())


@dp.callback_query(F.data.startswith("quick:"))
async def on_quick(query: CallbackQuery, http: httpx.AsyncClient) -> None:
    await query.answer()  # stops the spinner on the button; must be answered quickly
    key = query.data.removeprefix("quick:")
    if key not in QUICK_QUESTIONS or query.message is None:
        return
    _, question = QUICK_QUESTIONS[key]
    if question is None:
        await query.message.answer(ORDER_PROMPT)
        return
    await query.bot.send_chat_action(query.message.chat.id, ChatAction.TYPING)
    answer, actions = await ask_agent(http, f"tg-{query.from_user.id}", question)
    await send_answer(query.message, answer, actions)


def is_operator_chat(message: Message) -> bool:
    """True in the operator chat: the private chat of the operator, or the support group.

    Anyone inside that chat is an operator, so the group must contain only your team.
    """
    return settings.operator_chat_id != 0 and message.chat.id == settings.operator_chat_id


def in_operator_topic(message: Message) -> bool:
    """A plain message written inside a topic of the operator group (not the main chat)."""
    return (
        is_operator_chat(message)
        and message.chat.type != "private"
        and message.message_thread_id is not None
    )


@dp.message(Command("chatid"))
async def on_chatid(message: Message) -> None:
    await message.answer(f"This chat's id: {message.chat.id}")


async def handoff_of_topic(http: httpx.AsyncClient, thread_id: int) -> dict | None:
    """The open handoff of a topic; None if the topic has none. Raises httpx.HTTPError."""
    response = await http.get(
        f"{settings.api_url}/handoffs/by-thread/{thread_id}",
        headers={"X-Admin-Key": settings.admin_key},
    )
    if response.status_code == 404:
        return None
    response.raise_for_status()
    return response.json()


async def close_topic(message: Message, handoff: dict) -> None:
    """Mark the topic done and close it, so the group shows only the conversations in progress."""
    thread_id = handoff.get("operator_thread_id")
    if not thread_id:
        return
    name = finished_topic_title(handoff["id"], handoff["customer_id"])
    try:
        try:
            await message.bot.edit_forum_topic(
                settings.operator_chat_id,
                thread_id,
                name=name,
                icon_custom_emoji_id=CLOSED_TOPIC_ICON,
            )
        except TelegramBadRequest:  # the icon was refused: the tick in the name is enough
            await message.bot.edit_forum_topic(settings.operator_chat_id, thread_id, name=name)
        await message.bot.close_forum_topic(settings.operator_chat_id, thread_id)
    except TelegramAPIError:
        logger.warning("could not close topic %s", thread_id, exc_info=True)


def parse_reply(text: str) -> tuple[int, str] | None:
    """'/reply 82 Hello' -> (82, 'Hello'); None if the command is malformed."""
    parts = text.split(maxsplit=2)
    if len(parts) != 3 or not parts[1].isdigit() or not parts[2].strip():
        return None
    return int(parts[1]), parts[2].strip()


@dp.message(Command("reply"))
async def on_reply(message: Message, http: httpx.AsyncClient) -> None:
    """The operator answers a handed-over customer: /reply <handoff id> <text>."""
    # Only the operator chat. Anyone else gets silence: no hint that this command exists.
    if not is_operator_chat(message):
        return

    parsed = parse_reply(message.text or "")
    if parsed is None:
        await message.answer("Usage: /reply <handoff id> <text>")
        return
    await deliver_reply(message, http, *parsed)


@dp.message(F.text, ~F.text.startswith("/"), in_operator_topic)
async def on_operator_topic_text(message: Message, http: httpx.AsyncClient) -> None:
    """Writing in a handoff topic IS the answer: no command needed."""
    try:
        handoff = await handoff_of_topic(http, message.message_thread_id)
    except httpx.HTTPError:
        logger.exception("could not look up the topic")
        await message.answer("The API is not answering, nothing was sent.")
        return
    if handoff is None:
        await message.answer("This topic has no open handoff, nothing was sent.")
        return
    await deliver_reply(message, http, handoff["id"], message.text.strip())


async def deliver_reply(
    message: Message, http: httpx.AsyncClient, handoff_id: int, reply_text: str
) -> None:
    admin = {"X-Admin-Key": settings.admin_key}
    try:
        response = await http.get(f"{settings.api_url}/handoffs/{handoff_id}", headers=admin)
        if response.status_code == 404:
            await message.answer(f"Handoff #{handoff_id} not found.")
            return
        response.raise_for_status()
        handoff = response.json()
    except httpx.HTTPError:
        logger.exception("could not load handoff %s", handoff_id)
        await message.answer("The API is not answering, nothing was sent.")
        return

    if handoff["status"] != "open":
        await message.answer(f"Handoff #{handoff_id} is already answered, nothing was sent.")
        return
    if not handoff["customer_id"].startswith("tg-"):
        await message.answer("This customer is not from Telegram, I cannot write to them.")
        return

    # A private chat id equals the user id, so tg-<id> is also the chat to write to.
    customer_chat = int(handoff["customer_id"].removeprefix("tg-"))
    try:
        await message.bot.send_message(
            customer_chat,
            support_message(reply_text, settings.shop_name),
            parse_mode="HTML",
        )
    except TelegramAPIError:
        logger.exception("could not send the reply of handoff %s", handoff_id)
        await message.answer(
            "Telegram refused to deliver the message (the customer may have blocked the bot). "
            "The handoff stays open."
        )
        return

    # Recorded only AFTER delivery, so the agent later knows what the customer was told.
    # The handoff stays open: the customer may answer, and then the operator continues.
    try:
        response = await http.post(
            f"{settings.api_url}/handoffs/{handoff_id}/reply",
            headers=admin,
            json={"text": reply_text},
        )
        response.raise_for_status()
    except httpx.HTTPError:
        logger.exception("could not record the reply of handoff %s", handoff_id)
        await message.answer("Sent, but I could not save it in the history. Do not send it again.")
        return
    if message.message_thread_id is not None:
        await message.answer("Sent. /close ends the chat.")
    else:
        await message.answer(
            f"Sent. Handoff #{handoff_id} stays open: /close {handoff_id} when done."
        )


@dp.message(Command("close"))
async def on_close(message: Message, http: httpx.AsyncClient) -> None:
    """The operator ends the human conversation: /close <handoff id>. The agent is back.

    Inside a handoff topic the number is not needed: plain /close closes this topic's handoff.
    """
    if not is_operator_chat(message):
        return

    parts = (message.text or "").split()
    if len(parts) == 1 and message.message_thread_id is not None:
        try:
            topic_handoff = await handoff_of_topic(http, message.message_thread_id)
        except httpx.HTTPError:
            logger.exception("could not look up the topic")
            await message.answer("The API is not answering, nothing was closed.")
            return
        if topic_handoff is None:
            await message.answer("This topic has no open handoff.")
            return
        handoff_id = topic_handoff["id"]
    elif len(parts) == 2 and parts[1].isdigit():
        handoff_id = int(parts[1])
    else:
        await message.answer("Usage: /close <handoff id>")
        return

    try:
        response = await http.post(
            f"{settings.api_url}/handoffs/{handoff_id}/resolve",
            headers={"X-Admin-Key": settings.admin_key},
        )
    except httpx.HTTPError:
        logger.exception("could not close handoff %s", handoff_id)
        await message.answer("The API is not answering, nothing was closed.")
        return
    if response.status_code == 404:
        await message.answer(f"Handoff #{handoff_id} not found.")
        return
    if response.status_code == 409:
        await message.answer(f"Handoff #{handoff_id} is already closed.")
        return
    response.raise_for_status()

    customer_id = response.json()["customer_id"]
    if customer_id.startswith("tg-"):
        try:
            await message.bot.send_message(
                int(customer_id.removeprefix("tg-")),
                CLOSED_MESSAGE,
                reply_markup=quick_keyboard(),
            )
        except TelegramAPIError:
            logger.exception("could not tell the customer of handoff %s", handoff_id)
    await message.answer(f"Handoff #{handoff_id} is closed.")
    await close_topic(message, response.json())


API_KEY_HEADER = "X-API-Key"


@dp.message(Command("new"), F.chat.type == "private")
async def on_new(message: Message, http: httpx.AsyncClient) -> None:
    """Start a fresh conversation: the agent will not see the old messages."""
    customer_id = f"tg-{message.from_user.id}"
    try:
        response = await http.post(
            f"{settings.api_url}/conversations",
            headers={API_KEY_HEADER: settings.api_key},
            json={"customer_id": customer_id},
        )
        response.raise_for_status()
    except httpx.HTTPError:
        logger.exception("could not start a conversation")
        await message.answer("Sorry, something went wrong. Please try again later.")
        return
    await message.answer(
        "Started a new conversation. Your old ones are kept: /chats lets you go back to them."
    )


def chats_keyboard(data: dict) -> InlineKeyboardMarkup:
    """One button per conversation; the active one is marked. Button data: 'switch:<id>'."""
    rows = []
    for item in data["items"]:
        mark = "✅ " if item["id"] == data["active"] else ""
        button = InlineKeyboardButton(
            text=f"{mark}{item['title']}", callback_data=f"switch:{item['id']}"
        )
        rows.append([button])
    return InlineKeyboardMarkup(inline_keyboard=rows)


@dp.message(Command("chats"), F.chat.type == "private")
async def on_chats(message: Message, http: httpx.AsyncClient) -> None:
    customer_id = f"tg-{message.from_user.id}"
    try:
        response = await http.get(
            f"{settings.api_url}/conversations",
            headers={API_KEY_HEADER: settings.api_key},
            params={"customer_id": customer_id},
        )
        response.raise_for_status()
        data = response.json()
    except httpx.HTTPError:
        logger.exception("could not list conversations")
        await message.answer("Sorry, something went wrong. Please try again later.")
        return
    await message.answer(
        "Your conversations (tap one to continue it):", reply_markup=chats_keyboard(data)
    )


@dp.callback_query(F.data.startswith("switch:"))
async def on_switch(query: CallbackQuery, http: httpx.AsyncClient) -> None:
    # The customer comes from Telegram, never from the button: a forged button for somebody
    # else's conversation is refused by the API (404).
    customer_id = f"tg-{query.from_user.id}"
    conversation_id = query.data.removeprefix("switch:")
    try:
        response = await http.put(
            f"{settings.api_url}/conversations/active",
            headers={API_KEY_HEADER: settings.api_key},
            json={"customer_id": customer_id, "conversation_id": conversation_id},
        )
        if response.status_code == 404:
            await query.answer("This conversation was not found.", show_alert=True)
            return
        response.raise_for_status()
    except httpx.HTTPError:
        logger.exception("could not switch the conversation")
        await query.answer("Sorry, something went wrong.", show_alert=True)
        return
    await query.answer("Switched. Write your next message.")  # the small toast in Telegram


ACTION_RESULTS = {
    "cancelled": "Done: order {order} is cancelled.",
    "already_cancelled": "Order {order} was already cancelled.",
    "declined": "OK, order {order} stays as it is.",
    "failed": "Order {order} could not be cancelled: {detail}. Nothing was changed.",
}


async def _answer_action(query: CallbackQuery, http: httpx.AsyncClient, verb: str) -> None:
    # Who pressed comes from Telegram, never from the button. An action of somebody else
    # is "not found" for this customer (the API answers 404).
    customer_id = f"tg-{query.from_user.id}"
    action_id = query.data.split(":", 1)[1]
    try:
        response = await http.post(
            f"{settings.api_url}/actions/{action_id}/{verb}",
            headers={API_KEY_HEADER: settings.api_key},
            json={"customer_id": customer_id},
        )
        if response.status_code == 404:
            await query.answer("This request was not found.", show_alert=True)
            return
        if response.status_code == 409:
            await query.answer("This request has expired or was already handled.", show_alert=True)
            await _remove_buttons(query)
            return
        response.raise_for_status()
        result = response.json()
    except httpx.HTTPError:
        logger.exception("could not %s the action", verb)
        await query.answer("Sorry, something went wrong. Please try again.", show_alert=True)
        return

    await query.answer()
    await _remove_buttons(query)  # a second tap is impossible: the buttons are gone
    template = ACTION_RESULTS.get(result["status"], "Done.")
    if query.message is not None:
        await query.message.answer(
            template.format(order=result["order_id"], detail=result.get("detail"))
        )


async def _remove_buttons(query: CallbackQuery) -> None:
    if query.message is not None:
        try:
            await query.message.edit_reply_markup(reply_markup=None)
        except TelegramAPIError:
            pass  # the message is too old or already edited: not worth failing for


@dp.callback_query(F.data.startswith("confirm:"))
async def on_confirm(query: CallbackQuery, http: httpx.AsyncClient) -> None:
    await _answer_action(query, http, "confirm")


@dp.callback_query(F.data.startswith("decline:"))
async def on_decline(query: CallbackQuery, http: httpx.AsyncClient) -> None:
    await _answer_action(query, http, "decline")


@dp.message(F.text, F.chat.type == "private")
async def on_text(message: Message, http: httpx.AsyncClient) -> None:
    logger.info(f"from_user.id={message.from_user.id}  chat.id={message.chat.id}")
    await message.bot.send_chat_action(message.chat.id, ChatAction.TYPING)  # "typing..."

    customer_id = f"tg-{message.from_user.id}"
    answer, actions = await ask_agent(http, customer_id, message.text)

    await send_answer(message, answer, actions)


@dp.message(F.chat.type == "private")
async def on_other(message: Message) -> None:
    await message.answer("I can only read text messages for now.")


async def main() -> None:
    if not settings.telegram_bot_token:
        raise SystemExit("TELEGRAM_BOT_TOKEN is empty in .env")
    logging.basicConfig(level=logging.INFO)
    bot = Bot(settings.telegram_bot_token)
    # One HTTP client for the whole bot (connection reuse). The agent can take a while:
    # several model calls and tools, so the timeout is generous.
    async with httpx.AsyncClient(timeout=60) as http:
        dp["http"] = http
        await dp.start_polling(bot)


if __name__ == "__main__":
    asyncio.run(main())
