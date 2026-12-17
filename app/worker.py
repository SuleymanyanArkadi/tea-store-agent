import asyncio
import logging
import time
from collections.abc import Callable

from aiogram import Bot
from aiogram.exceptions import TelegramAPIError, TelegramBadRequest
from sqlalchemy import func

from app.config import settings
from app.db import SessionLocal
from app.jobs import claim_next, mark_done, mark_failed, requeue_stuck
from app.knowledge import ingest_document
from app.models import Handoff
from app.operator import OPEN_TOPIC_ICON, topic_title

logger = logging.getLogger(__name__)


async def handle_echo(payload: dict) -> None:
    if payload.get("fail"):
        raise RuntimeError("asked to fail")
    logger.info("Echo: %s", payload.get("message"))


async def send_to_operator(text: str, thread_id: int | None = None) -> None:
    """Send a plain-text Telegram message to the operator chat (into a topic if given)."""
    if not settings.telegram_bot_token or settings.operator_chat_id == 0:
        raise RuntimeError("TELEGRAM_BOT_TOKEN or OPERATOR_CHAT_ID is not set in .env")

    async with Bot(settings.telegram_bot_token) as bot:
        try:
            await bot.send_message(settings.operator_chat_id, text, message_thread_id=thread_id)
        except TelegramBadRequest as e:
            if thread_id is None or "thread" not in str(e).lower():
                raise
            # Somebody deleted the topic: the message must not be lost, so it goes to the group.
            logger.warning("topic %s is gone, writing to the main chat", thread_id)
            await bot.send_message(settings.operator_chat_id, text)


async def open_operator_topic(handoff: Handoff) -> int | None:
    """In a group with Topics: create one topic for this handoff, return its id.

    Returns None (plain messages into the chat) when the operator chat is private, is a group
    without Topics, or the bot may not create topics: handoffs must still reach the operator.
    """
    if settings.operator_chat_id >= 0:  # private chats have positive ids, groups negative
        return None
    async with Bot(settings.telegram_bot_token) as bot:
        try:
            chat = await bot.get_chat(settings.operator_chat_id)
            if not chat.is_forum:
                return None
            title = topic_title(handoff.id, handoff.customer_id)
            try:
                topic = await bot.create_forum_topic(
                    settings.operator_chat_id, title, icon_custom_emoji_id=OPEN_TOPIC_ICON
                )
            except TelegramBadRequest:  # no icon is better than no topic
                topic = await bot.create_forum_topic(settings.operator_chat_id, title)
        except TelegramAPIError:
            logger.warning("cannot create a topic for handoff %s", handoff.id, exc_info=True)
            return None
    return topic.message_thread_id


async def ensure_operator_topic(session, handoff: Handoff) -> None:
    """Give the handoff a topic if it has none yet (and the operator chat can have topics)."""
    if handoff.operator_thread_id is not None:
        return
    thread_id = await open_operator_topic(handoff)
    if thread_id is not None:
        handoff.operator_thread_id = thread_id
        # Saved at once: if the message that follows fails, the retry must reuse this topic.
        await session.commit()


async def handle_notify_operator(payload) -> None:
    async with SessionLocal() as session:
        if "handoff_id" not in payload:
            raise ValueError("notify_operator: payload has no handoff_id")
        handoff = await session.get(Handoff, payload["handoff_id"])
        if handoff is None:
            raise ValueError(f"notify_operator: handoff {payload['handoff_id']} not found")

        if handoff.notified_at is not None:
            # The job runs at least once, maybe twice (a worker died after "sending").
            # The operator must not get the same message again.
            logger.info("handoff %s was already notified, skipping", handoff.id)
            return

        await ensure_operator_topic(session, handoff)

        if handoff.operator_thread_id is None:
            how_to = f"Reply: /reply {handoff.id} <text>   Close: /close {handoff.id}"
        else:
            how_to = "Write your answer here and the customer gets it. /close ends the chat."
        text = (
            f"New handoff #{handoff.id}\nCustomer: {handoff.customer_id}\n"
            f"Reason: {handoff.reason}\n\n{how_to}"
        )

        await send_to_operator(text, thread_id=handoff.operator_thread_id)

        # Mark AFTER sending: a crash in between gives a duplicate, never a lost message.
        handoff.notified_at = func.now()
        await session.commit()


async def handle_forward_to_operator(payload: dict) -> None:
    """Human mode: show the operator what the customer wrote. May repeat after a crash;
    a duplicate line in the operator chat is harmless, a lost message is not."""
    if "handoff_id" not in payload or "text" not in payload:
        raise ValueError("forward_to_operator: payload needs handoff_id and text")
    async with SessionLocal() as session:
        handoff = await session.get(Handoff, payload["handoff_id"])
        if handoff is None:
            raise ValueError(f"forward_to_operator: handoff {payload['handoff_id']} not found")
        # A handoff opened before the group had Topics (or while the bot lacked the right)
        # gets its topic now, at the customer's next message.
        await ensure_operator_topic(session, handoff)
    if handoff.operator_thread_id is None:
        how_to = f"Reply: /reply {handoff.id} <text>   Close: /close {handoff.id}"
    else:
        how_to = "Write your answer here. /close ends the chat."
    await send_to_operator(
        f"Handoff #{handoff.id}, customer {handoff.customer_id} writes:\n{payload['text']}\n\n"
        f"{how_to}",
        thread_id=handoff.operator_thread_id,
    )


async def handle_ingest_document(payload):
    if "filename" not in payload or "content" not in payload:
        raise ValueError("ingest_document: payload has no filename or content")

    async with SessionLocal() as session:
        fragments_count = await ingest_document(session, payload["filename"], payload["content"])
        logger.info("INGEST_DOCUMENT: new document fragments count %s", fragments_count)


HANDLERS: dict[str, Callable] = {
    "echo": handle_echo,
    "notify_operator": handle_notify_operator,
    "ingest_document": handle_ingest_document,
    "forward_to_operator": handle_forward_to_operator,
}
POLL_SECONDS = 1
REQUEUE_EVERY = 30  # secs


async def process_one() -> bool:
    """Take one job and run it. Return False if the queue was empty."""
    async with SessionLocal() as session:
        job = await claim_next(session)
    if job is None:
        return False

    try:
        handler = HANDLERS.get(job.type)
        if handler is None:
            raise ValueError(f"unknown job type: {job.type}")
        await handler(job.payload)
    except Exception as e:  # noqa: BLE001  any handler failure becomes a retry
        async with SessionLocal() as session:
            await mark_failed(session, job.id, str(e))
    else:
        async with SessionLocal() as session:
            await mark_done(session, job.id)

    return True


async def run_worker() -> None:
    last_requeue = 0.0
    while True:
        if time.monotonic() - last_requeue > REQUEUE_EVERY:
            async with SessionLocal() as session:
                await requeue_stuck(session, 300)
                last_requeue = time.monotonic()

        did_work = await process_one()
        if not did_work:
            await asyncio.sleep(POLL_SECONDS)


if __name__ == "__main__":
    logging.basicConfig(level=logging.INFO)
    try:
        asyncio.run(run_worker())
    except KeyboardInterrupt:
        print("worker stopped")
