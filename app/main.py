"""The HTTP API.  Run:  uv run uvicorn app.main:app --reload
Interactive docs: http://127.0.0.1:8000/docs
"""

import secrets
from collections.abc import AsyncIterator

from anthropic import AsyncAnthropic
from fastapi import Depends, FastAPI, Header, HTTPException
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.actions import (
    ActionNotFound,
    ActionNotPending,
    confirm_action,
    decline_action,
    history_note,
)
from app.agent import RequestContext, answer
from app.config import settings
from app.conversations import get_active, list_conversations, start_new, switch_to
from app.db import SessionLocal
from app.handoffs import (
    HandoffNotOpen,
    add_operator_reply,
    forward_customer_message,
    get_open_handoff,
    is_expired,
    resolve_handoff,
)
from app.history import (
    ConversationChanged,
    count_user_messages_today,
    load_history,
    save_messages,
    trim_history,
)
from app.jobs import enqueue
from app.models import Handoff, Job
from app.orders import get_order
from app.schemas import (
    ActionIn,
    ActionResultOut,
    ChatIn,
    ChatOut,
    DocumentIn,
    NewConversationIn,
    OrderOut,
    ReplyIn,
    SwitchConversationIn,
)

client = AsyncAnthropic(api_key=settings.anthropic_api_key)
app = FastAPI(title="Tea store agent")

HUMAN_MODE_ANSWER = "\U0001f4e8 Your message is with our support team. They will reply here."


async def get_session() -> AsyncIterator[AsyncSession]:
    """A dependency: FastAPI calls it for each request and passes the result to the endpoint."""
    async with SessionLocal() as session:
        yield session


@app.get("/health")
async def health() -> dict:
    return {"status": "ok"}


async def require_api_key(x_api_key: str = Header(default="")) -> None:
    if not settings.api_key or not secrets.compare_digest(x_api_key, settings.api_key):
        raise HTTPException(401, "Invalid API key")


async def require_admin_key(x_admin_key: str = Header(default="")) -> None:
    if not settings.admin_key or not secrets.compare_digest(x_admin_key, settings.admin_key):
        raise HTTPException(401, "Invalid admin key")


@app.get("/orders/{order_id}", dependencies=[Depends(require_api_key)])
async def get_order_endpoint(
    order_id: str, customer_id: str, session: AsyncSession = Depends(get_session)
) -> OrderOut:
    order = await get_order(session, order_id, customer_id)
    if not order:
        raise HTTPException(status_code=404, detail="Order not found")
    return OrderOut.model_validate(order)


@app.post("/chat", dependencies=[Depends(require_api_key)])
async def chat_endpoint(chat_in: ChatIn) -> ChatOut:
    async with SessionLocal() as session:
        # Checked before the model is called: a refused request costs nothing.
        limit = settings.daily_message_limit
        if limit and await count_user_messages_today(session, chat_in.customer_id) >= limit:
            raise HTTPException(429, "Daily message limit reached")
        # The channel may name the conversation; otherwise it is the customer's active one.
        conversation_id = chat_in.conversation_id or await get_active(session, chat_in.customer_id)
        # Human mode: while a handoff is open, the agent stays silent and a person answers.
        handoff = await get_open_handoff(session, chat_in.customer_id)
        if handoff and is_expired(handoff, settings.human_mode_hours):
            await resolve_handoff(session, handoff.id, "expired")
            handoff = None
        if handoff:
            await forward_customer_message(session, handoff, conversation_id, chat_in.message)
            return ChatOut(answer=HUMAN_MODE_ANSWER)
        stored = await load_history(session, chat_in.customer_id, conversation_id)
    # `before` counts what the DATABASE holds: save_messages compares it with the real
    # count to detect a concurrent write. The model gets only the (trimmed) end of it.
    before = len(stored)
    history = trim_history(stored, settings.max_history_chars)
    shown = len(history)

    history.append({"role": "user", "content": chat_in.message})
    ctx = RequestContext(customer_id=chat_in.customer_id, conversation_id=conversation_id)
    response = await answer(client, ctx, history)

    try:
        async with SessionLocal() as session:
            await save_messages(
                session,
                chat_in.customer_id,
                conversation_id,
                history[shown:],
                expected_count=before,
            )
    except ConversationChanged:
        # Another message of this conversation was saved while the model was thinking.
        raise HTTPException(409, "The conversation changed meanwhile, please send it again")

    return ChatOut(answer=response, actions=ctx.actions)


async def _finish_action(action_id: str, customer_id: str, run) -> ActionResultOut:
    """Shared by confirm and decline: run it, map errors, note the outcome in the history."""
    try:
        async with SessionLocal() as session:
            result = await run(session, action_id, customer_id)
    except ActionNotFound:
        raise HTTPException(404, "Action not found")
    except ActionNotPending as e:
        raise HTTPException(409, f"Action is {e.status}")

    async with SessionLocal() as session:
        await save_messages(
            session,
            customer_id,
            result["conversation_id"],
            [{"role": "assistant", "content": history_note(result)}],
        )
    failed = "error" in result
    return ActionResultOut(
        status="failed" if failed else result["status"],
        order_id=result["order_id"],
        detail=result.get("error"),
    )


@app.post("/actions/{action_id}/confirm", dependencies=[Depends(require_api_key)])
async def confirm_action_endpoint(action_id: str, body: ActionIn) -> ActionResultOut:
    return await _finish_action(action_id, body.customer_id, confirm_action)


@app.post("/actions/{action_id}/decline", dependencies=[Depends(require_api_key)])
async def decline_action_endpoint(action_id: str, body: ActionIn) -> ActionResultOut:
    return await _finish_action(action_id, body.customer_id, decline_action)


@app.post("/documents", status_code=202, dependencies=[Depends(require_admin_key)])
async def documents_endpoint(
    document: DocumentIn, session: AsyncSession = Depends(get_session)
) -> dict:
    job_id = await enqueue(
        session, "ingest_document", {"filename": document.filename, "content": document.content}
    )
    await session.commit()
    return {"job_id": job_id}


@app.get("/jobs/{job_id}", dependencies=[Depends(require_admin_key)])
async def get_job_endpoint(job_id: int, session: AsyncSession = Depends(get_session)) -> dict:
    job = await session.get(Job, job_id)

    if job is None:
        raise HTTPException(status_code=404, detail="Job not found")

    return {"status": job.status, "attempts": job.attempts, "last_error": job.last_error}


def _handoff_out(handoff: Handoff) -> dict:
    return {
        "id": handoff.id,
        "customer_id": handoff.customer_id,
        "conversation_id": handoff.conversation_id,
        "reason": handoff.reason,
        "status": handoff.status,
        "operator_thread_id": handoff.operator_thread_id,
    }


@app.get("/handoffs/by-thread/{thread_id}", dependencies=[Depends(require_admin_key)])
async def get_handoff_by_thread_endpoint(
    thread_id: int, session: AsyncSession = Depends(get_session)
) -> dict:
    """The OPEN handoff that has this topic in the operator group (the bot's topic -> handoff)."""
    result = await session.execute(
        select(Handoff).where(Handoff.operator_thread_id == thread_id, Handoff.status == "open")
    )
    handoff = result.scalars().first()
    if handoff is None:
        raise HTTPException(404, "No open handoff in this topic")
    return _handoff_out(handoff)


@app.get("/handoffs/{handoff_id}", dependencies=[Depends(require_admin_key)])
async def get_handoff_endpoint(
    handoff_id: int, session: AsyncSession = Depends(get_session)
) -> dict:
    handoff = await session.get(Handoff, handoff_id)
    if handoff is None:
        raise HTTPException(404, "Handoff not found")
    return _handoff_out(handoff)


@app.post("/handoffs/{handoff_id}/resolve", dependencies=[Depends(require_admin_key)])
async def resolve_handoff_endpoint(
    handoff_id: int, session: AsyncSession = Depends(get_session)
) -> dict:
    try:
        handoff = await resolve_handoff(session, handoff_id)
    except HandoffNotOpen:
        raise HTTPException(409, "Handoff is already resolved")
    if handoff is None:
        raise HTTPException(404, "Handoff not found")
    return _handoff_out(handoff)


@app.post("/handoffs/{handoff_id}/reply", dependencies=[Depends(require_admin_key)])
async def reply_handoff_endpoint(
    handoff_id: int, body: ReplyIn, session: AsyncSession = Depends(get_session)
) -> dict:
    """Record what the operator wrote (the bot has already delivered it). Does not close."""
    try:
        handoff = await add_operator_reply(session, handoff_id, body.text)
    except HandoffNotOpen:
        raise HTTPException(409, "Handoff is already closed")
    if handoff is None:
        raise HTTPException(404, "Handoff not found")
    return _handoff_out(handoff)


@app.get("/conversations", dependencies=[Depends(require_api_key)])
async def list_conversations_endpoint(
    customer_id: str, session: AsyncSession = Depends(get_session)
) -> dict:
    return await list_conversations(session, customer_id)


@app.post("/conversations", status_code=201, dependencies=[Depends(require_api_key)])
async def new_conversation_endpoint(
    body: NewConversationIn, session: AsyncSession = Depends(get_session)
) -> dict:
    return {"id": await start_new(session, body.customer_id)}


@app.put("/conversations/active", dependencies=[Depends(require_api_key)])
async def switch_conversation_endpoint(
    body: SwitchConversationIn, session: AsyncSession = Depends(get_session)
) -> dict:
    # Only the customer's own conversations: the same check protects every other channel too.
    if not await switch_to(session, body.customer_id, body.conversation_id):
        raise HTTPException(404, "Conversation not found")
    return {"id": body.conversation_id}
