"""Lesson 6: the HTTP API.  Run:  uv run uvicorn app.main:app --reload
Then open http://127.0.0.1:8000/docs : FastAPI builds this page from your code.
"""

import secrets
from collections.abc import AsyncIterator

from anthropic import AsyncAnthropic
from fastapi import Depends, FastAPI, Header, HTTPException
from sqlalchemy.ext.asyncio import AsyncSession

from app.db import SessionLocal

app = FastAPI(title="Tea store agent")

# Conversations live in memory for now (lost on restart). A later lesson moves them to the DB.
HISTORIES: dict[str, list[dict]] = {}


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


# TODO 3: GET /orders/{order_id} -> OrderOut.
#   Use get_order(session, order_id) with session = Depends(get_session).
#   Unknown order -> HTTPException(404). Protect it with Depends(require_api_key).


# TODO 4: POST /chat (body ChatIn) -> ChatOut.
#   Take the history for conversation_id from HISTORIES (create an empty list if new),
#   append the user message, call answer(client, history) from app.agent, return the text.
#   Create ONE AsyncAnthropic(api_key=settings.anthropic_api_key) for the whole app, not per request.
#   Protect it with the API key as well.

_ = (secrets, Depends, Header, HTTPException, AsyncAnthropic)  # remove when you use them
