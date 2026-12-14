"""Telegram bot: a thin client of our API. Run (the API must be running):
    uv run python -m app.bot

The bot does not call the agent directly: it sends every message to POST /chat, like any
other channel. The API keeps history, locks and checks; the bot only says WHO is writing
(customer_id = tg-<Telegram user id>, which Telegram vouches for).

Customer commands: /new starts a new conversation, /chats lists them and switches.
Operator commands (only the operator chat): /reply <id> <text>, /close <id>.
"""

import asyncio
import logging
import re

import httpx
from aiogram import Bot, Dispatcher, F
from aiogram.enums import ChatAction
from aiogram.exceptions import TelegramAPIError
from aiogram.filters import Command, CommandStart
from aiogram.types import CallbackQuery, InlineKeyboardButton, InlineKeyboardMarkup, Message

from app.config import settings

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


async def ask_agent(http: httpx.AsyncClient, customer_id: str, text: str) -> str:
    if len(text) > 2000:
        return "Your message is too long, please shorten it to 2000 characters"

    try:
        response = await http.post(
            f"{settings.api_url}/chat",
            headers={"X-API-Key": settings.api_key},
            # No conversation_id: the API uses the customer's active conversation.
            json={"customer_id": customer_id, "message": text},
        )
        if response.status_code == 409:
            return "I'm still answering your previous message, please send it again."
        if response.status_code == 429:
            return "You have reached today's message limit. Please come back tomorrow."

        response.raise_for_status()
        return plain_text(response.json()["answer"])
    except httpx.TimeoutException:
        logger.warning("timeout")
        return "Sorry, this is taking too long. Please try again."
    except httpx.HTTPError:
        logger.exception("chat request failed")
        return "Sorry, something went wrong. Please try again later."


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


@dp.message(CommandStart())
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
    answer = await ask_agent(http, f"tg-{query.from_user.id}", question)
    await query.message.answer(answer)


def parse_reply(text: str) -> tuple[int, str] | None:
    """'/reply 82 Hello' -> (82, 'Hello'); None if the command is malformed."""
    parts = text.split(maxsplit=2)
    if len(parts) != 3 or not parts[1].isdigit() or not parts[2].strip():
        return None
    return int(parts[1]), parts[2].strip()


@dp.message(Command("reply"))
async def on_reply(message: Message, http: httpx.AsyncClient) -> None:
    """The operator answers a handed-over customer: /reply <handoff id> <text>."""
    # Only the operator. Anyone else gets silence: no hint that this command exists.
    if message.from_user is None or message.from_user.id != settings.operator_chat_id:
        return

    parsed = parse_reply(message.text or "")
    if parsed is None:
        await message.answer("Usage: /reply <handoff id> <text>")
        return
    handoff_id, reply_text = parsed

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
            customer_chat, f"Message from our support team:\n\n{reply_text}"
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
    await message.answer(f"Sent. Handoff #{handoff_id} stays open: /close {handoff_id} when done.")


@dp.message(Command("close"))
async def on_close(message: Message, http: httpx.AsyncClient) -> None:
    """The operator ends the human conversation: /close <handoff id>. The agent is back."""
    if message.from_user is None or message.from_user.id != settings.operator_chat_id:
        return

    parts = (message.text or "").split()
    if len(parts) != 2 or not parts[1].isdigit():
        await message.answer("Usage: /close <handoff id>")
        return
    handoff_id = int(parts[1])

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
                "Our support conversation is closed. I'm the assistant again, ask me anything.",
            )
        except TelegramAPIError:
            logger.exception("could not tell the customer of handoff %s", handoff_id)
    await message.answer(f"Handoff #{handoff_id} is closed.")


API_KEY_HEADER = "X-API-Key"


@dp.message(Command("new"))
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


@dp.message(Command("chats"))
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


@dp.message(F.text)
async def on_text(message: Message, http: httpx.AsyncClient) -> None:
    logger.info(f"from_user.id={message.from_user.id}  chat.id={message.chat.id}")
    await message.bot.send_chat_action(message.chat.id, ChatAction.TYPING)  # "typing..."

    customer_id = f"tg-{message.from_user.id}"
    answer = await ask_agent(http, customer_id, message.text)

    await message.answer(answer)


@dp.message()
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
