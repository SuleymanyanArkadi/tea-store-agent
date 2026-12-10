"""Lesson 6: the HTTP API.  Run:  uv run uvicorn app.main:app --reload
Then open http://127.0.0.1:8000/docs : FastAPI builds this page from your code.
"""

import secrets
from collections.abc import AsyncIterator

from anthropic import AsyncAnthropic
from fastapi import Depends, FastAPI, Header, HTTPException
from sqlalchemy.ext.asyncio import AsyncSession

from app.agent import RequestContext, answer
from app.config import settings
from app.db import SessionLocal
from app.history import ConversationChanged, load_history, save_messages
from app.jobs import enqueue
from app.models import Job
from app.orders import get_order
from app.schemas import ChatIn, ChatOut, DocumentIn, OrderOut

client = AsyncAnthropic(api_key=settings.anthropic_api_key)
app = FastAPI(title="Tea store agent")


async def get_session() -> AsyncIterator[AsyncSession]:
    """A dependency: FastAPI calls it for each request and passes the result to the endpoint."""
    async with SessionLocal() as session:
        yield session


@app.get("/health")
async def health() -> dict:
    return {"status": "ok"}


# TODO 2: an API-key check, used as a dependency.
#   async def require_api_key(x_api_key: str = Header(default="")) -> None:
#   If settings.api_key is empty or the key does not match -> raise HTTPException(401).
#   Compare with secrets.compare_digest(a, b), not ==  (find out why in the lesson questions).
async def require_api_key(x_api_key: str = Header(default="")) -> None:
    if not settings.api_key or not secrets.compare_digest(x_api_key, settings.api_key):
        raise HTTPException(401, "Invalid API key")


async def require_admin_key(x_admin_key: str = Header(default="")) -> None:
    if not settings.admin_key or not secrets.compare_digest(x_admin_key, settings.admin_key):
        raise HTTPException(401, "Invalid admin key")


# TODO 3: GET /orders/{order_id} -> OrderOut.
#   Use get_order(session, order_id) with session = Depends(get_session).
#   Unknown order -> HTTPException(404). Protect it with Depends(require_api_key).
@app.get("/orders/{order_id}", dependencies=[Depends(require_api_key)])
async def get_order_endpoint(
    order_id: str, customer_id: str, session: AsyncSession = Depends(get_session)
) -> OrderOut:
    order = await get_order(session, order_id, customer_id)
    if not order:
        raise HTTPException(status_code=404, detail="Order not found")
    return OrderOut.model_validate(order)


# TODO 4: POST /chat (body ChatIn) -> ChatOut.
#   Take the history for conversation_id from HISTORIES (create an empty list if new),
#   append the user message, call answer(client, history) from app.agent, return the text.
#   Create ONE AsyncAnthropic(api_key=settings.anthropic_api_key) for the whole app, not per request.
#   Protect it with the API key as well.
@app.post("/chat", dependencies=[Depends(require_api_key)])
async def chat_endpoint(chat_in: ChatIn) -> ChatOut:
    async with SessionLocal() as session:
        history = await load_history(session, chat_in.customer_id, chat_in.conversation_id)
    before = len(history)

    history.append({"role": "user", "content": chat_in.message})
    ctx = RequestContext(customer_id=chat_in.customer_id, conversation_id=chat_in.conversation_id)
    response = await answer(client, ctx, history)

    try:
        async with SessionLocal() as session:
            await save_messages(
                session,
                chat_in.customer_id,
                chat_in.conversation_id,
                history[before:],
                expected_count=before,
            )
    except ConversationChanged:
        # Another message of this conversation was saved while the model was thinking.
        raise HTTPException(409, "The conversation changed meanwhile, please send it again")

    return ChatOut(answer=response)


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
