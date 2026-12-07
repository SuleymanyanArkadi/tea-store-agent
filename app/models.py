"""Lesson 4, part B: the Order model.

TODO 1: write class Order(Base) that describes the SAME table you created by hand:
  id (str, primary key), status (str), carrier (str or None), eta (date or None),
  created_at (datetime with timezone, server default now()).
Use SQLAlchemy 2 style:  id: Mapped[str] = mapped_column(primary_key=True)
and  Mapped[str | None]  for columns that may be empty.
Docs: https://docs.sqlalchemy.org/en/20/orm/mapped_attributes.html (try yourself first).
"""

from app.db import Base  # noqa: F401
