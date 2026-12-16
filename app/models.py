from datetime import date, datetime
from decimal import Decimal
from typing import Any

from sqlalchemy import Computed, DateTime, Index, Numeric, func
from sqlalchemy.dialects.postgresql import JSONB, TSVECTOR
from sqlalchemy.orm import Mapped, mapped_column

from app.db import Base


class Order(Base):
    __tablename__ = "orders"
    id: Mapped[str] = mapped_column(primary_key=True)
    customer_id: Mapped[str] = mapped_column(index=True)
    status: Mapped[str]
    carrier: Mapped[str | None] = mapped_column(nullable=True)
    eta: Mapped[date | None] = mapped_column(nullable=True)
    delivered_on: Mapped[date | None] = mapped_column(nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())


class Message(Base):
    __tablename__ = "messages"
    id: Mapped[int] = mapped_column(autoincrement=True, primary_key=True)
    customer_id: Mapped[str]
    conversation_id: Mapped[str]
    role: Mapped[str]
    content: Mapped[Any] = mapped_column(JSONB)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())

    __table_args__ = (Index("ix_messages_conversation", "customer_id", "conversation_id", "id"),)


class CustomerState(Base):
    """Which conversation is the customer's current one (one row per customer)."""

    __tablename__ = "customer_state"
    customer_id: Mapped[str] = mapped_column(primary_key=True)
    active_conversation_id: Mapped[str]
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())


class KnowledgeChunk(Base):
    __tablename__ = "knowledge_chunks"
    id: Mapped[int] = mapped_column(primary_key=True, autoincrement=True)
    source: Mapped[str]
    title: Mapped[str]
    text: Mapped[str]
    search: Mapped[str | None] = mapped_column(
        TSVECTOR,
        Computed(
            "setweight(to_tsvector('english', title), 'A') || setweight(to_tsvector('english', text), 'B')",
            persisted=True,
        ),
        deferred=True,
    )
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())

    __table_args__ = (Index("ix_knowledge_chunks_search", "search", postgresql_using="gin"),)


class Handoff(Base):
    __tablename__ = "handoffs"
    id: Mapped[int] = mapped_column(primary_key=True, autoincrement=True)
    customer_id: Mapped[str]
    conversation_id: Mapped[str]
    reason: Mapped[str]
    status: Mapped[str] = mapped_column(server_default="open")
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())
    notified_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    # When the operator chat is a forum group, every handoff gets its own topic (this id).
    operator_thread_id: Mapped[int | None] = mapped_column(nullable=True)

    __table_args__ = (
        Index(
            "uq_handoffs_open",
            "customer_id",
            "conversation_id",
            unique=True,
            postgresql_where=(status == "open"),
        ),
    )


class PendingAction(Base):
    """A risky action the agent asked for; it runs only when the customer confirms it.

    The model can only CREATE this row. Running it needs a button press by the customer
    (the channel vouches who pressed), so the model alone can never cancel an order.
    """

    __tablename__ = "pending_actions"
    id: Mapped[str] = mapped_column(primary_key=True)  # random token, used in the button
    customer_id: Mapped[str] = mapped_column(index=True)
    conversation_id: Mapped[str]
    kind: Mapped[str]  # "cancel_order"
    params: Mapped[dict] = mapped_column(JSONB)  # {"order_id": "T-1004"}
    status: Mapped[str] = mapped_column(server_default="pending")  # pending/done/declined/expired
    result: Mapped[dict | None] = mapped_column(JSONB, nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())


class LlmCall(Base):
    """One call to the model: what it used and what it cost (see app/usage.py)."""

    __tablename__ = "llm_calls"
    id: Mapped[int] = mapped_column(primary_key=True, autoincrement=True)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), index=True
    )
    request_id: Mapped[str] = mapped_column(index=True)  # one customer message = one request
    customer_id: Mapped[str]
    conversation_id: Mapped[str]
    model: Mapped[str]
    step: Mapped[int]  # 1 = first model call of the request, 2 = after the tools, ...
    input_tokens: Mapped[int]  # NOT counting cache reads and writes
    output_tokens: Mapped[int]
    cache_write_tokens: Mapped[int]
    cache_read_tokens: Mapped[int]
    cost_usd: Mapped[Decimal | None] = mapped_column(Numeric(12, 6), nullable=True)
    latency_ms: Mapped[int]


class Job(Base):
    __tablename__ = "jobs"
    id: Mapped[int] = mapped_column(primary_key=True, autoincrement=True)
    type: Mapped[str]
    payload: Mapped[dict] = mapped_column(JSONB)
    status: Mapped[str] = mapped_column(server_default="pending")
    attempts: Mapped[int] = mapped_column(server_default="0")
    max_attempts: Mapped[int] = mapped_column(server_default="3")
    last_error: Mapped[str | None] = mapped_column(nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())
    # A pending job is taken only when this time has come (a retry waits here: backoff).
    run_after: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())
    started_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)

    __table_args__ = (
        Index(
            "ix_jobs_status",
            "id",
            postgresql_where=(status == "pending"),
        ),
    )
