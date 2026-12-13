"""Lesson 11 experiment: the smallest Telegram bot. No agent, no API yet.

Run:  uv run python -m lessons.lesson11_hello_bot      (stop with Ctrl+C)
Then write to your bot in Telegram and watch this terminal.

What to notice:
  * update.from_user.id  - who wrote. Telegram vouches for it: a user cannot fake it.
                           This becomes our customer_id ("tg-<id>"), never the message text.
  * update.chat.id       - where to answer. In a private chat it equals the user id.
                           Your own chat id is the OPERATOR_CHAT_ID for handoffs.
  * long polling         - the bot ASKS Telegram "anything new?" in a loop. No public URL needed,
                           good for development. A webhook (Telegram calls US) needs HTTPS.
"""

import asyncio
import logging

from aiogram import Bot, Dispatcher, F
from aiogram.enums import ChatAction
from aiogram.filters import CommandStart
from aiogram.types import Message

from app.config import settings

dp = Dispatcher()


@dp.message(CommandStart())
async def on_start(message: Message) -> None:
    await message.answer("Hi! I am the Leaf & Cup test bot. Write me anything.")


@dp.message(F.text)
async def on_text(message: Message) -> None:
    print(f"from_user.id={message.from_user.id}  chat.id={message.chat.id}  text={message.text!r}")
    await message.bot.send_chat_action(message.chat.id, ChatAction.TYPING)  # "typing..."
    await asyncio.sleep(2)  # pretend the agent is thinking
    await message.answer(f"You wrote: {message.text}\nYour Telegram id: {message.from_user.id}")


@dp.message()
async def on_other(message: Message) -> None:
    await message.answer("I only understand text messages.")


async def main() -> None:
    if not settings.telegram_bot_token:
        raise SystemExit("TELEGRAM_BOT_TOKEN is empty in .env: create a bot with @BotFather first")
    logging.basicConfig(level=logging.INFO)
    bot = Bot(settings.telegram_bot_token)
    await dp.start_polling(bot)


if __name__ == "__main__":
    asyncio.run(main())
