"""Lesson 4, part B: the Order model.

TODO 1: write class Order(Base) that describes the SAME table you created by hand:
  id (str, primary key), status (str), carrier (str or None), eta (date or None),
  created_at (datetime with timezone, server default now()).
Use SQLAlchemy 2 style:  id: Mapped[str] = mapped_column(primary_key=True)
and  Mapped[str | None]  for columns that may be empty.
Docs: https://docs.sqlalchemy.org/en/20/orm/mapped_attributes.html (try yourself first).
"""

from datetime import date, datetime

from sqlalchemy import Computed, DateTime, Index, func
from sqlalchemy.dialects.postgresql import TSVECTOR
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

    __table_args__ = (
        Index(
            "uq_handoffs_open",
            "customer_id",
            "conversation_id",
            unique=True,
            postgresql_where=(status == "open"),
        ),
    )
